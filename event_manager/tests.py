from datetime import timedelta
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from integrations.models import Application
from authentication.test_helpers import assign_test_role

from .adapters import (
    CRMDestinationAdapter,
    DeliveryConfirmation,
    DialerDestinationAdapter,
    HRMDestinationAdapter,
    DestinationDeliveryError,
    DestinationNotConfigured,
    ProjectManagementDestinationAdapter,
    adapter_for,
)
from .models import EntityMapping, EventDefinition, IntegrationEvent
from .processor import (
    EventProcessingDisabled,
    _claim_next_event,
    _finish_success,
    process_pending_events,
    recover_stale_processing,
)
from .serializers import EntityMappingSerializer
from .services import RetryLimitReached, apply_mapping, ingest_event, retry_event


class EventWorkflowTests(TestCase):
    def setUp(self):
        self.source = Application.objects.create(name='CRM')
        self.destination = Application.objects.create(name='PROJECT')
        self.definition = EventDefinition.objects.create(
            source_application=self.source,
            destination_application=self.destination,
            event_type='crm.deal.updated',
            required_fields=['deal.id'],
        )
        self.staff = get_user_model().objects.create_user(
            username='event-admin',
            password='test-password',
            is_staff=True,
        )
        assign_test_role(self.staff, 'application_admin')

    def test_ingest_is_idempotent_and_rejects_reused_key_with_different_payload(self):
        event, created = ingest_event(
            source_application=self.source,
            event_type=self.definition.event_type,
            idempotency_key='event-1',
            payload={'deal': {'id': 42}},
        )
        duplicate, duplicate_created = ingest_event(
            source_application=self.source,
            event_type=self.definition.event_type,
            idempotency_key='event-1',
            payload={'deal': {'id': 42}},
        )
        self.assertTrue(created)
        self.assertFalse(duplicate_created)
        self.assertEqual(event.pk, duplicate.pk)
        self.assertEqual(IntegrationEvent.objects.count(), 1)

        with self.assertRaisesMessage(Exception, 'This key was already used'):
            ingest_event(
                source_application=self.source,
                event_type=self.definition.event_type,
                idempotency_key='event-1',
                payload={'deal': {'id': 43}},
            )

    def test_ingest_requires_an_active_route_and_required_fields(self):
        with self.assertRaisesMessage(Exception, 'Missing required event fields'):
            ingest_event(
                source_application=self.source,
                event_type=self.definition.event_type,
                idempotency_key='missing',
                payload={'deal': {}},
            )
        self.definition.status = EventDefinition.Status.PAUSED
        self.definition.save(update_fields=('status',))
        with self.assertRaisesMessage(Exception, 'No active route'):
            ingest_event(
                source_application=self.source,
                event_type=self.definition.event_type,
                idempotency_key='paused',
                payload={'deal': {'id': 42}},
            )

    def test_retry_queues_failed_events_and_enforces_max_attempts(self):
        event = IntegrationEvent.objects.create(
            definition=self.definition,
            source_application=self.source,
            destination_application=self.destination,
            event_type=self.definition.event_type,
            idempotency_key='retry-1',
            payload={'deal': {'id': 42}},
            status=IntegrationEvent.Status.FAILED,
        )
        retried = retry_event(event.pk)
        self.assertEqual(retried.status, IntegrationEvent.Status.PENDING)
        self.assertEqual(retried.retry_count, 1)

        retried.status = IntegrationEvent.Status.FAILED
        retried.retry_count = retried.max_attempts
        retried.save(update_fields=('status', 'retry_count'))
        with self.assertRaises(RetryLimitReached):
            retry_event(retried.pk)

    def test_field_mapping_transforms_nested_values(self):
        mapping = EntityMapping.objects.create(
            source_application=self.source,
            destination_application=self.destination,
            name='Deal to project',
            field_mappings=[
                {'src': 'deal.name', 'dst': 'project.title', 'transform': 'Trim'},
                {'src': 'deal.amount', 'dst': 'project.budget', 'transform': 'Number'},
            ],
        )
        result = apply_mapping(mapping, {'deal': {'name': '  Sale  ', 'amount': '12'}})
        self.assertEqual(result, {'project': {'title': 'Sale', 'budget': 12}})

    def test_event_routes_require_staff_access(self):
        client = APIClient()
        response = client.get('/api/events/definitions/')
        self.assertIn(response.status_code, (401, 403))
        client.force_authenticate(self.staff)
        response = client.get('/api/events/definitions/')
        self.assertEqual(response.status_code, 200)


class EventProcessorTests(TestCase):
    def setUp(self):
        self.source = Application.objects.create(name='CRM')
        self.destination = Application.objects.create(name='DIALER')
        self.definition = EventDefinition.objects.create(
            source_application=self.source,
            destination_application=self.destination,
            event_type='contact.created',
            required_fields=['contact.id'],
        )

    def test_all_application_adapters_use_their_own_configuration_and_fail_closed(self):
        project = Application.objects.create(name='PROJECT')
        hrm = Application.objects.create(name='HRM')
        adapters = (
            (self.source, CRMDestinationAdapter),
            (self.destination, DialerDestinationAdapter),
            (project, ProjectManagementDestinationAdapter),
            (hrm, HRMDestinationAdapter),
        )
        for application, expected_class in adapters:
            with self.subTest(application=application.name):
                adapter = adapter_for(application)
                self.assertIsInstance(adapter, expected_class)
                self.assertEqual(adapter.api_service.application.pk, application.pk)
                self.assertFalse(expected_class.documentation_verified)
                with self.assertRaises(DestinationNotConfigured):
                    adapter.deliver(
                        event=None,
                        payload={},
                        idempotency_key='test-key',
                    )

    def test_custom_application_has_no_destination_adapter_until_documented(self):
        application = Application.objects.create(
            name='Custom Accounting',
            application_type='CUSTOM',
        )

        with self.assertRaises(DestinationNotConfigured):
            adapter_for(application)

    def create_event(self, **overrides):
        values = {
            'definition': self.definition,
            'source_application': self.source,
            'destination_application': self.destination,
            'event_type': self.definition.event_type,
            'idempotency_key': 'contact-created-1',
            'payload': {'contact': {'id': 42, 'name': '  Ada  '}},
        }
        values.update(overrides)
        return IntegrationEvent.objects.create(**values)

    @override_settings(EVENT_DELIVERY_ENABLED=True, EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_confirmed_mock_delivery_applies_mapping_and_marks_processed(self):
        event = self.create_event()
        EntityMapping.objects.create(
            source_application=self.source,
            destination_application=self.destination,
            name='Contact to Dialer',
            field_mappings=[
                {'src': 'contact.id', 'dst': 'person.id', 'required': True},
                {'src': 'contact.name', 'dst': 'person.name', 'transform': 'Trim'},
            ],
        )
        adapter = Mock()
        adapter.deliver.return_value = DeliveryConfirmation(confirmed=True, status_code=201)

        results = process_pending_events(adapter_factory=lambda application: adapter)

        event.refresh_from_db()
        self.assertEqual(len(results), 1)
        self.assertEqual(event.status, IntegrationEvent.Status.PROCESSED)
        self.assertIsNotNone(event.processed_at)
        self.assertIsNone(event.processing_started_at)
        self.assertEqual(event.delivery_attempts, 1)
        adapter.deliver.assert_called_once()
        self.assertEqual(adapter.deliver.call_args.kwargs['payload'], {
            'person': {'id': 42, 'name': 'Ada'},
        })
        self.assertEqual(adapter.deliver.call_args.kwargs['idempotency_key'], event.idempotency_key)

    @override_settings(EVENT_DELIVERY_ENABLED=True, EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_mismatched_route_is_failed_without_destination_call(self):
        event = self.create_event(event_type='contact.updated')
        adapter = Mock()

        process_pending_events(adapter_factory=lambda application: adapter)

        event.refresh_from_db()
        self.assertEqual(event.status, IntegrationEvent.Status.FAILED)
        self.assertIn('no longer matches', event.error_message)
        adapter.deliver.assert_not_called()

    @override_settings(EVENT_DELIVERY_ENABLED=True, EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_missing_route_required_field_fails_before_destination_call(self):
        event = self.create_event(payload={'contact': {'name': 'Ada'}})
        adapter = Mock()

        process_pending_events(adapter_factory=lambda application: adapter)

        event.refresh_from_db()
        self.assertEqual(event.status, IntegrationEvent.Status.FAILED)
        self.assertIn('Missing required event fields', event.error_message)
        adapter.deliver.assert_not_called()

    @override_settings(EVENT_DELIVERY_ENABLED=True, EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_required_mapping_field_error_is_failed_without_destination_call(self):
        event = self.create_event()
        EntityMapping.objects.create(
            source_application=self.source,
            destination_application=self.destination,
            name='Invalid contact mapping',
            field_mappings=[
                {'src': 'contact.email', 'dst': 'person.email', 'required': True},
            ],
        )
        adapter = Mock()

        process_pending_events(adapter_factory=lambda application: adapter)

        event.refresh_from_db()
        self.assertEqual(event.status, IntegrationEvent.Status.FAILED)
        self.assertIn('Missing required source field', event.error_message)
        adapter.deliver.assert_not_called()

    @override_settings(EVENT_DELIVERY_ENABLED=True, EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_retryable_failure_uses_bounded_backoff_and_stops_at_attempt_limit(self):
        event = self.create_event(max_attempts=2)
        adapter = Mock()
        adapter.deliver.side_effect = DestinationDeliveryError('Temporary destination failure.', retryable=True)

        first_result = process_pending_events(adapter_factory=lambda application: adapter)
        event.refresh_from_db()
        self.assertEqual(first_result[0].status, IntegrationEvent.Status.PENDING)
        self.assertEqual(event.delivery_attempts, 1)
        self.assertEqual(event.retry_count, 1)
        self.assertIsNotNone(event.next_retry_at)

        event.next_retry_at = timezone.now() - timedelta(seconds=1)
        event.save(update_fields=('next_retry_at',))
        second_result = process_pending_events(adapter_factory=lambda application: adapter)
        event.refresh_from_db()
        self.assertEqual(second_result[0].status, IntegrationEvent.Status.FAILED)
        self.assertEqual(event.delivery_attempts, 2)
        self.assertIsNone(event.next_retry_at)
        self.assertEqual(adapter.deliver.call_count, 2)

    @override_settings(EVENT_DELIVERY_ENABLED=True, EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_claimed_event_cannot_be_claimed_or_delivered_twice(self):
        event = self.create_event()
        claim = _claim_next_event()
        self.assertEqual(claim[0], event.pk)
        adapter = Mock()

        results = process_pending_events(adapter_factory=lambda application: adapter)

        self.assertEqual(results, [])
        adapter.deliver.assert_not_called()
        event.refresh_from_db()
        self.assertEqual(event.status, IntegrationEvent.Status.PROCESSING)
        self.assertEqual(event.delivery_attempts, 1)

    def test_expired_worker_cannot_finalize_a_reclaimed_event(self):
        event = self.create_event()
        first_event_id, first_token = _claim_next_event()
        event.refresh_from_db()
        event.processing_started_at = timezone.now() - timedelta(minutes=10)
        event.save(update_fields=('processing_started_at',))
        self.assertEqual(recover_stale_processing(lease_seconds=60), 1)
        self.assertEqual(retry_event(event.pk).status, IntegrationEvent.Status.PENDING)
        second_event_id, second_token = _claim_next_event()
        self.assertEqual(first_event_id, second_event_id)
        self.assertNotEqual(first_token, second_token)

        result = _finish_success(
            event.pk,
            first_token,
            DeliveryConfirmation(confirmed=True, status_code=201),
            1,
        )

        event.refresh_from_db()
        self.assertEqual(result.status, IntegrationEvent.Status.PROCESSING)
        self.assertEqual(event.status, IntegrationEvent.Status.PROCESSING)
        self.assertEqual(event.processing_token, second_token)

    @override_settings(EVENT_DELIVERY_ENABLED=False, EXTERNAL_APPLICATION_APIS_ENABLED=False)
    def test_disabled_delivery_leaves_pending_event_untouched(self):
        event = self.create_event()
        adapter_factory = Mock()

        with self.assertRaisesMessage(EventProcessingDisabled, 'disabled'):
            process_pending_events(adapter_factory=adapter_factory)

        event.refresh_from_db()
        self.assertEqual(event.status, IntegrationEvent.Status.PENDING)
        self.assertEqual(event.delivery_attempts, 0)
        adapter_factory.assert_not_called()

    @override_settings(EVENT_DELIVERY_ENABLED=False, EXTERNAL_APPLICATION_APIS_ENABLED=False)
    def test_background_command_refuses_to_run_while_delivery_is_disabled(self):
        with self.assertRaisesMessage(CommandError, 'Event delivery is disabled'):
            call_command('process_events', once=True)

    @override_settings(EVENT_DELIVERY_ENABLED=True, EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_background_command_refuses_unverified_destination_adapters(self):
        with self.assertRaisesMessage(CommandError, 'No verified destination adapters'):
            call_command('process_events', once=True)

    @override_settings(EVENT_DELIVERY_ENABLED=True, EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_unconfigured_default_adapter_fails_closed_without_http(self):
        event = self.create_event()

        with self.assertRaisesMessage(EventProcessingDisabled, 'No verified destination adapters'):
            process_pending_events()

        event.refresh_from_db()
        self.assertEqual(event.status, IntegrationEvent.Status.PENDING)
        self.assertEqual(event.delivery_attempts, 0)
        adapter = adapter_for(self.destination)
        with self.assertRaises(DestinationNotConfigured):
            adapter.deliver(
                event=event,
                payload=event.payload,
                idempotency_key=event.idempotency_key,
            )

    def test_expired_processing_lease_fails_for_manual_reconciliation(self):
        event = self.create_event(
            status=IntegrationEvent.Status.PROCESSING,
            processing_started_at=timezone.now() - timedelta(minutes=10),
        )

        recovered = recover_stale_processing(lease_seconds=60)

        event.refresh_from_db()
        self.assertEqual(recovered, 1)
        self.assertEqual(event.status, IntegrationEvent.Status.FAILED)
        self.assertIn('outcome is unknown', event.error_message)


class EventMappingValidationTests(TestCase):
    def test_malformed_mapping_entries_return_validation_errors(self):
        source = Application.objects.create(name='CRM')
        destination = Application.objects.create(name='DIALER')
        mapping = EntityMapping.objects.create(
            source_application=source,
            destination_application=destination,
            name='Malformed mapping',
            field_mappings=['not-an-object'],
        )

        with self.assertRaisesMessage(Exception, 'must be an object'):
            apply_mapping(mapping, {'contact': {'id': 1}})

    def test_mapping_serializer_rejects_non_string_transform_and_non_boolean_required(self):
        source = Application.objects.create(name='CRM')
        destination = Application.objects.create(name='DIALER')
        for field_mapping in (
            {'src': 'contact.id', 'dst': 'person.id', 'transform': []},
            {'src': 'contact.id', 'dst': 'person.id', 'required': 'yes'},
        ):
            with self.subTest(field_mapping=field_mapping):
                serializer = EntityMappingSerializer(data={
                    'name': 'Contact mapping',
                    'source': source.name,
                    'destination': destination.name,
                    'field_mappings': [field_mapping],
                    'is_active': True,
                })
                self.assertFalse(serializer.is_valid())
