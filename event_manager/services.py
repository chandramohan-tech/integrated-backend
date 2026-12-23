from datetime import datetime, timezone as datetime_timezone

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from monitoring.models import IntegrationLog

from .models import EventDefinition, EntityMapping, IntegrationEvent


class RetryLimitReached(Exception):
    pass


def ingest_event(*, source_application, event_type, idempotency_key, payload):
    if not isinstance(payload, dict):
        raise ValidationError({'payload': 'Event payload must be a JSON object.'})

    existing = IntegrationEvent.objects.filter(
        source_application=source_application,
        idempotency_key=idempotency_key,
    ).first()
    if existing is not None:
        if existing.event_type != event_type or existing.payload != payload:
            raise ValidationError({'idempotency_key': 'This key was already used for a different event.'})
        return existing, False

    definition = EventDefinition.objects.filter(
        source_application=source_application,
        event_type=event_type,
        status=EventDefinition.Status.ACTIVE,
    ).first()
    if definition is None:
        raise ValidationError({'event_type': 'No active route is configured for this event type.'})

    missing_fields = missing_required_fields(payload, definition.required_fields)
    if missing_fields:
        raise ValidationError({'payload': f'Missing required event fields: {", ".join(missing_fields)}.'})

    defaults = {
        'definition': definition,
        'destination_application': definition.destination_application,
        'event_type': event_type,
        'payload': payload,
        'status': IntegrationEvent.Status.PENDING,
    }
    try:
        with transaction.atomic():
            event, created = IntegrationEvent.objects.get_or_create(
                source_application=source_application,
                idempotency_key=idempotency_key,
                defaults=defaults,
            )
    except IntegrityError:
        event = IntegrationEvent.objects.get(
            source_application=source_application,
            idempotency_key=idempotency_key,
        )
        created = False
        if event.event_type != event_type or event.payload != payload:
            raise ValidationError({'idempotency_key': 'This key was already used for a different event.'})

    if created:
        IntegrationLog.objects.create(
            application=source_application,
            event_type=event_type,
            destination=definition.destination_application.name,
            status=IntegrationLog.Status.WARNING,
            message='Event queued for background processing; outbound delivery is disabled until configured.',
        )
    return event, created


@transaction.atomic
def retry_event(event_id):
    event = IntegrationEvent.objects.select_for_update().get(pk=event_id)
    if event.status != IntegrationEvent.Status.FAILED:
        raise ValidationError({'detail': 'Only failed events can be retried.'})
    if event.retry_count >= event.max_attempts or event.delivery_attempts >= event.max_attempts:
        raise RetryLimitReached('This event has reached its retry limit.')

    event.retry_count += 1
    event.status = IntegrationEvent.Status.PENDING
    event.next_retry_at = timezone.now()
    event.processing_started_at = None
    event.processing_token = None
    event.error_message = 'Manually queued for retry.'
    event.save(update_fields=(
        'retry_count',
        'status',
        'next_retry_at',
        'processing_started_at',
        'processing_token',
        'error_message',
        'updated_at',
    ))
    IntegrationLog.objects.create(
        application=event.source_application,
        event_type=event.event_type,
        destination=event.destination_application.name,
        status=IntegrationLog.Status.WARNING,
        message='Manual retry queued for the background event processor.',
    )
    return event


def _read_path(payload, path):
    if not isinstance(path, str) or not path or any(not part for part in path.split('.')):
        raise KeyError(path)
    value = payload
    for part in path.split('.'):
        if not isinstance(value, dict) or part not in value:
            raise KeyError(path)
        value = value[part]
    return value


def missing_required_fields(payload, required_fields):
    if not isinstance(required_fields, list) or any(
        not isinstance(field, str) or not field.strip()
        for field in required_fields
    ):
        raise ValidationError({'required_fields': 'The route contains invalid required fields.'})
    missing = []
    for field in required_fields:
        try:
            _read_path(payload, field)
        except KeyError:
            missing.append(field)
    return missing


def _write_path(payload, path, value):
    if not isinstance(path, str) or not path or any(not part for part in path.split('.')):
        raise ValueError('Destination field path is invalid.')
    parts = path.split('.')
    destination = payload
    for part in parts[:-1]:
        existing = destination.get(part)
        if existing is None:
            existing = {}
            destination[part] = existing
        if not isinstance(existing, dict):
            raise ValueError(f'Destination path conflicts at {part}.')
        destination = existing
    destination[parts[-1]] = value


def _transform_value(value, transform):
    if transform == 'None':
        return value
    if transform == 'Trim':
        if not isinstance(value, str):
            raise ValueError('Trim can only be applied to text values.')
        return value.strip()
    if transform == 'Lowercase':
        if not isinstance(value, str):
            raise ValueError('Lowercase can only be applied to text values.')
        return value.lower()
    if transform == 'Uppercase':
        if not isinstance(value, str):
            raise ValueError('Uppercase can only be applied to text values.')
        return value.upper()
    if transform == 'Number':
        if isinstance(value, bool):
            raise ValueError('Boolean values cannot be converted to numbers.')
        return float(value) if '.' in str(value) else int(value)
    if transform == 'ISO Date':
        if not isinstance(value, str):
            raise ValueError('ISO Date can only be applied to text values.')
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, timezone=datetime_timezone.utc)
        return parsed.isoformat()
    raise ValueError(f'Unsupported transform: {transform}.')


def apply_mapping(mapping: EntityMapping, payload):
    if not isinstance(payload, dict):
        raise ValidationError({'payload': 'Mapping input must be a JSON object.'})
    if not isinstance(mapping.field_mappings, list):
        raise ValidationError({'field_mappings': 'Configured field mappings must be a list.'})
    result = {}
    errors = []
    for index, field_mapping in enumerate(mapping.field_mappings):
        if not isinstance(field_mapping, dict):
            errors.append(f'Mapping {index + 1} must be an object.')
            continue
        source_field = field_mapping.get('src') or field_mapping.get('source_field')
        destination_field = field_mapping.get('dst') or field_mapping.get('destination_field')
        if not isinstance(source_field, str) or not source_field.strip():
            errors.append(f'Mapping {index + 1} has no valid source field path.')
            continue
        if not isinstance(destination_field, str) or not destination_field.strip():
            errors.append(f'Mapping {index + 1} has no valid destination field path.')
            continue
        source_field = source_field.strip()
        destination_field = destination_field.strip()
        if any(not part for part in source_field.split('.')):
            errors.append(f'{source_field}: source field path is invalid.')
            continue
        if any(not part for part in destination_field.split('.')):
            errors.append(f'{destination_field}: destination field path is invalid.')
            continue
        required = field_mapping.get('required', False)
        if not isinstance(required, bool):
            errors.append(f'{source_field}: required flag must be a boolean.')
            continue
        try:
            value = _read_path(payload, source_field)
        except KeyError:
            if required:
                errors.append(f'Missing required source field: {source_field}.')
            continue
        try:
            value = _transform_value(value, field_mapping.get('transform', 'None'))
            _write_path(result, destination_field, value)
        except (TypeError, ValueError, OverflowError) as error:
            errors.append(f'{source_field}: {error}')
    if errors:
        raise ValidationError({'field_mappings': errors})
    return result
