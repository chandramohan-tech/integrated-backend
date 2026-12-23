import logging
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from monitoring.models import IntegrationLog

from .adapters import (
    DeliveryConfirmation,
    DestinationDeliveryError,
    adapter_for,
    configured_destination_names,
)
from .models import EntityMapping, EventDefinition, IntegrationEvent
from .services import apply_mapping, missing_required_fields


logger = logging.getLogger(__name__)
MAX_BATCH_SIZE = 100
MAX_ERROR_LENGTH = 4000
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 1800


class EventProcessingDisabled(Exception):
    pass


@dataclass(frozen=True)
class EventProcessingResult:
    event_id: int
    status: str
    message: str


def outbound_delivery_enabled():
    return bool(
        settings.EVENT_DELIVERY_ENABLED
        and settings.EXTERNAL_APPLICATION_APIS_ENABLED
    )


def _write_log(event, status, message, *, duration_ms=None, http_status=None):
    IntegrationLog.objects.create(
        application=event.source_application,
        event_type=event.event_type,
        destination=event.destination_application.name,
        status=status,
        message=message[:500],
        duration_ms=duration_ms,
        http_status=http_status,
    )


@transaction.atomic
def _claim_next_event(destination_names=None):
    now = timezone.now()
    events = IntegrationEvent.objects.filter(
        status=IntegrationEvent.Status.PENDING,
    ).filter(
        Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now),
    ).select_related(
        'source_application',
        'destination_application',
    ).order_by('created_at', 'pk')
    if destination_names is not None:
        events = events.filter(destination_application__name__in=destination_names)

    lock_options = {
        'skip_locked': connection.features.has_select_for_update_skip_locked,
    }
    if connection.features.has_select_for_update_of:
        lock_options['of'] = ('self',)
    events = events.select_for_update(**lock_options)
    while True:
        event = events.first()
        if event is None:
            return None
        if event.delivery_attempts >= event.max_attempts:
            event.status = IntegrationEvent.Status.FAILED
            event.next_retry_at = None
            event.processing_token = None
            event.error_message = 'Maximum processing attempts reached.'
            event.save(update_fields=(
                'status',
                'next_retry_at',
                'processing_token',
                'error_message',
                'updated_at',
            ))
            _write_log(
                event,
                IntegrationLog.Status.FAILED,
                'Event stopped because its maximum processing attempts were reached.',
            )
            continue
        event.status = IntegrationEvent.Status.PROCESSING
        event.processing_started_at = now
        event.processing_token = uuid.uuid4()
        event.delivery_attempts += 1
        event.next_retry_at = None
        event.save(update_fields=(
            'status',
            'processing_started_at',
            'processing_token',
            'delivery_attempts',
            'next_retry_at',
            'updated_at',
        ))
        return event.pk, event.processing_token


def _validate_route(event):
    route = event.definition
    if route is None or route.status != EventDefinition.Status.ACTIVE:
        raise ValidationError({'route': 'The event has no active route.'})
    if (
        route.source_application_id != event.source_application_id
        or route.destination_application_id != event.destination_application_id
        or route.event_type != event.event_type
    ):
        raise ValidationError({'route': 'The event no longer matches its configured route.'})
    if not isinstance(event.payload, dict):
        raise ValidationError({'payload': 'Event payload must be a JSON object.'})
    missing_fields = missing_required_fields(event.payload, route.required_fields)
    if missing_fields:
        raise ValidationError({
            'payload': f'Missing required event fields: {", ".join(missing_fields)}.',
        })
    return route


def _map_payload(event, route):
    mappings = list(EntityMapping.objects.filter(
        source_application_id=route.source_application_id,
        destination_application_id=route.destination_application_id,
        is_active=True,
    ).order_by('pk')[:2])
    if len(mappings) > 1:
        raise ValidationError({'mapping': 'More than one active mapping is configured for this route.'})
    if not mappings:
        return event.payload
    return apply_mapping(mappings[0], event.payload)


def _validation_message(error):
    def flatten(value):
        if isinstance(value, dict):
            return [message for item in value.values() for message in flatten(item)]
        if isinstance(value, (list, tuple)):
            return [message for item in value for message in flatten(item)]
        return [str(value)]

    messages = flatten(error.detail)
    return '; '.join(message for message in messages if message) or 'Event validation failed.'


def _retry_delay(attempt):
    delay = RETRY_BASE_SECONDS * (2 ** max(0, attempt - 1))
    return min(delay, RETRY_MAX_SECONDS)


@transaction.atomic
def _finish_success(event_id, processing_token, confirmation, duration_ms):
    event = IntegrationEvent.objects.select_for_update().select_related(
        'source_application',
        'destination_application',
    ).get(pk=event_id)
    if (
        event.status != IntegrationEvent.Status.PROCESSING
        or event.processing_token != processing_token
    ):
        return EventProcessingResult(event.pk, event.status, 'Processing ownership was lost; result discarded.')
    event.status = IntegrationEvent.Status.PROCESSED
    event.processed_at = timezone.now()
    event.processing_started_at = None
    event.processing_token = None
    event.next_retry_at = None
    event.error_message = ''
    event.save(update_fields=(
        'status',
        'processed_at',
        'processing_started_at',
        'processing_token',
        'next_retry_at',
        'error_message',
        'updated_at',
    ))
    _write_log(
        event,
        IntegrationLog.Status.SUCCESS,
        'Destination confirmed event delivery.',
        duration_ms=duration_ms,
        http_status=confirmation.status_code,
    )
    return EventProcessingResult(event.pk, event.status, 'Destination confirmed delivery.')


@transaction.atomic
def _finish_failure(
    event_id,
    processing_token,
    message,
    *,
    retryable,
    duration_ms=None,
    http_status=None,
):
    event = IntegrationEvent.objects.select_for_update().select_related(
        'source_application',
        'destination_application',
    ).get(pk=event_id)
    if (
        event.status != IntegrationEvent.Status.PROCESSING
        or event.processing_token != processing_token
    ):
        return EventProcessingResult(event.pk, event.status, 'Processing ownership was lost; result discarded.')

    event.error_message = message[:MAX_ERROR_LENGTH]
    event.processing_started_at = None
    event.processing_token = None
    can_retry = retryable and event.delivery_attempts < event.max_attempts
    if can_retry:
        event.status = IntegrationEvent.Status.PENDING
        event.retry_count += 1
        event.next_retry_at = timezone.now() + timedelta(
            seconds=_retry_delay(event.delivery_attempts),
        )
        log_status = IntegrationLog.Status.WARNING
        log_message = 'Delivery failed; a bounded retry was scheduled.'
    else:
        event.status = IntegrationEvent.Status.FAILED
        event.next_retry_at = None
        log_status = IntegrationLog.Status.FAILED
        log_message = 'Event processing failed; no further automatic retry is scheduled.'
    event.save(update_fields=(
        'status',
        'retry_count',
        'next_retry_at',
        'processing_started_at',
        'processing_token',
        'error_message',
        'updated_at',
    ))
    _write_log(
        event,
        log_status,
        log_message,
        duration_ms=duration_ms,
        http_status=http_status,
    )
    return EventProcessingResult(event.pk, event.status, event.error_message)


def _confirm_delivery(adapter, event, mapped_payload):
    confirmation = adapter.deliver(
        event=event,
        payload=mapped_payload,
        idempotency_key=event.idempotency_key,
    )
    if not isinstance(confirmation, DeliveryConfirmation):
        raise DestinationDeliveryError('Destination adapter returned no delivery confirmation.')
    if not confirmation.confirmed:
        raise DestinationDeliveryError(
            confirmation.detail or 'Destination did not confirm event delivery.',
        )
    if confirmation.status_code is not None and not 200 <= confirmation.status_code < 300:
        raise DestinationDeliveryError(
            'Destination returned a non-success HTTP status.',
        )
    return confirmation


def _process_claimed_event(event_id, processing_token, adapter_factory):
    started = time.monotonic()
    try:
        event = IntegrationEvent.objects.select_related(
            'definition',
            'source_application',
            'destination_application',
        ).get(pk=event_id)
        route = _validate_route(event)
        mapped_payload = _map_payload(event, route)
        adapter = adapter_factory(event.destination_application)
        confirmation = _confirm_delivery(adapter, event, mapped_payload)
    except ValidationError as error:
        return _finish_failure(
            event_id,
            processing_token,
            _validation_message(error),
            retryable=False,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
    except DestinationDeliveryError as error:
        return _finish_failure(
            event_id,
            processing_token,
            str(error),
            retryable=error.retryable,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
    except Exception as error:
        logger.error(
            'Unexpected event processing failure',
            extra={'event_id': event_id, 'error_type': error.__class__.__name__},
        )
        return _finish_failure(
            event_id,
            processing_token,
            f'Unexpected processor error ({error.__class__.__name__}).',
            retryable=False,
            duration_ms=round((time.monotonic() - started) * 1000),
        )

    return _finish_success(
        event_id,
        processing_token,
        confirmation,
        round((time.monotonic() - started) * 1000),
    )


def process_pending_events(*, batch_size=10, adapter_factory=adapter_for):
    if not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise ValueError(f'batch_size must be between 1 and {MAX_BATCH_SIZE}.')
    if not outbound_delivery_enabled():
        raise EventProcessingDisabled('Event delivery is disabled by configuration.')
    destination_names = None
    if adapter_factory is adapter_for:
        destination_names = configured_destination_names()
        if not destination_names:
            raise EventProcessingDisabled(
                'No verified destination adapters are implemented; pending events were not claimed.'
            )

    results = []
    for _ in range(batch_size):
        claim = _claim_next_event(destination_names=destination_names)
        if claim is None:
            break
        event_id, processing_token = claim
        results.append(_process_claimed_event(event_id, processing_token, adapter_factory))
    return results


@transaction.atomic
def recover_stale_processing(*, lease_seconds=None):
    if lease_seconds is None:
        lease_seconds = settings.EVENT_PROCESSING_LEASE_SECONDS
    if lease_seconds < 1:
        raise ValueError('lease_seconds must be positive.')
    cutoff = timezone.now() - timedelta(seconds=lease_seconds)
    stale_events = list(
        IntegrationEvent.objects.select_for_update().select_related(
            'source_application',
            'destination_application',
        ).filter(
            status=IntegrationEvent.Status.PROCESSING,
        ).filter(
            Q(processing_started_at__isnull=True)
            | Q(processing_started_at__lte=cutoff),
        ).order_by('pk')
    )
    for event in stale_events:
        event.status = IntegrationEvent.Status.FAILED
        event.next_retry_at = None
        event.processing_token = None
        event.error_message = (
            'Processing lease expired; delivery outcome is unknown. '
            'Verify the destination before retrying.'
        )
        event.save(update_fields=(
            'status',
            'next_retry_at',
            'processing_token',
            'error_message',
            'updated_at',
        ))
        _write_log(
            event,
            IntegrationLog.Status.FAILED,
            'Processing lease expired; delivery outcome requires reconciliation.',
        )
    return len(stale_events)
