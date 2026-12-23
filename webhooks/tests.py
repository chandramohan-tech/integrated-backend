import hashlib
import hmac
import json

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from integrations.models import Application
from authentication.test_helpers import assign_test_role

from .models import WebhookEndpoint


@override_settings(APPLICATION_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode('ascii'))
class WebhookWorkflowTests(TestCase):
    def setUp(self):
        self.source = Application.objects.create(name='HRM')
        self.destination = Application.objects.create(name='PROJECT')
        from event_manager.models import EventDefinition

        EventDefinition.objects.create(
            source_application=self.source,
            destination_application=self.destination,
            event_type='hrm.employee.created',
            required_fields=['employee.id'],
        )
        self.endpoint = WebhookEndpoint(
            source_application=self.source,
            name='Employee feed',
            target_url='https://example.test/events',
            event_types=['hrm.employee.created'],
        )
        self.endpoint.set_signing_secret('local-test-secret')
        self.endpoint.save()
        self.staff = get_user_model().objects.create_user(
            username='webhook-admin',
            password='test-password',
            is_staff=True,
        )
        assign_test_role(self.staff, 'application_admin')

    def _signed_request(self, payload, signature=None):
        body = json.dumps(payload).encode('utf-8')
        digest = hmac.new(b'local-test-secret', body, hashlib.sha256).hexdigest()
        client = APIClient()
        return client.post(
            f'/api/webhooks/inbound/{self.endpoint.token}/',
            body,
            content_type='application/json',
            HTTP_X_INTEGRATION_SIGNATURE=f'sha256={signature or digest}',
            HTTP_IDEMPOTENCY_KEY='external-event-1',
        )

    def test_inbound_webhook_verifies_signature_and_queues_event_idempotently(self):
        payload = {'event_type': 'hrm.employee.created', 'employee': {'id': 17}}
        first = self._signed_request(payload)
        duplicate = self._signed_request(payload)
        self.assertEqual(first.status_code, 202)
        self.assertEqual(duplicate.status_code, 200)
        self.assertTrue(duplicate.json()['duplicate'])

    def test_invalid_signature_is_rejected(self):
        response = self._signed_request(
            {'event_type': 'hrm.employee.created', 'employee': {'id': 17}},
            signature='bad-signature',
        )
        self.assertEqual(response.status_code, 401)

    def test_admin_can_create_webhook_without_exposing_stored_secret(self):
        client = APIClient()
        client.force_authenticate(self.staff)
        response = client.post('/api/webhooks/endpoints/', {
            'name': 'Calls',
            'source': 'HRM',
            'url': 'https://example.test/calls',
            'method': 'POST',
            'events': ['hrm.employee.created'],
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertIn('signing_secret_once', response.data)
        self.assertNotIn('secret_encrypted', response.data)
        self.assertNotIn('signing_secret', response.data)

        listed = client.get('/api/webhooks/endpoints/')
        self.assertNotIn('signing_secret_once', listed.data[0])
