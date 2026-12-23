from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from integrations.models import Application
from event_manager.models import EventDefinition, IntegrationEvent
from authentication.test_helpers import assign_test_role
from .models import IntegrationLog


class MonitoringApiTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username='monitor-admin',
            password='test-password',
            is_staff=True,
        )
        assign_test_role(self.staff, 'application_admin')
        source = Application.objects.create(name='CRM')
        destination = Application.objects.create(name='DIALER')
        route = EventDefinition.objects.create(
            source_application=source,
            destination_application=destination,
            event_type='crm.lead.updated',
        )
        IntegrationEvent.objects.create(
            definition=route,
            source_application=source,
            destination_application=destination,
            event_type=route.event_type,
            idempotency_key='metric-event',
            payload={'id': 1},
        )
        IntegrationLog.objects.create(
            application=source,
            event_type=route.event_type,
            destination='DIALER',
            status=IntegrationLog.Status.WARNING,
            message='Queued without an external connector.',
        )

    def test_summary_uses_real_event_counts_and_marks_unavailable_metrics(self):
        client = APIClient()
        client.force_authenticate(self.staff)
        response = client.get('/api/monitoring/summary/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['events_24h']['received'], 1)
        self.assertEqual(response.data['events_24h']['processing'], 0)
        self.assertEqual(response.data['events_24h']['processed'], 0)
        self.assertIsNone(response.data['resource_usage'])
        self.assertIsNone(response.data['latency'])
        self.assertIsNone(response.data['uptime'])

    def test_logs_are_staff_only_and_contain_safe_metadata(self):
        client = APIClient()
        denied = client.get('/api/monitoring/logs/')
        self.assertIn(denied.status_code, (401, 403))
        client.force_authenticate(self.staff)
        response = client.get('/api/monitoring/logs/?status=warning')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]['message'], 'Queued without an external connector.')
