import os
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from authentication.test_helpers import assign_test_role
from authentication.models import RoleAuditLog
from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from event_manager.models import EntityMapping, EventDefinition, IntegrationEvent
from webhooks.models import WebhookEndpoint

from .credentials import decrypt_credential, is_encrypted_credential
from .models import Application
from .serializers import ApplicationSerializer
from .services.authentication import (
    APIKeyAuthenticationProvider,
    AuthenticationProviderRegistry,
    BearerTokenAuthenticationProvider,
    OAuth2AuthenticationProvider,
    OAuth2TokenSet,
)
from .services.http_client import (
    ApplicationConfigurationError,
    ApplicationHTTPClient,
    AuthenticationProviderUnavailable,
    ExternalAPIsDisabled,
)


class InitialDataCommandTests(TestCase):
    def test_health_check_confirms_database_is_available(self):
        response = self.client.get('/healthz/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})

    def test_seed_is_idempotent_and_preserves_existing_application_configuration(self):
        application = Application.objects.create(
            name='CRM',
            description='Production configuration',
            status='CONNECTED',
            base_url='https://crm.example.test',
        )

        call_command('seed_initial_data')
        call_command('seed_initial_data')

        self.assertEqual(Application.objects.count(), 4)
        self.assertSetEqual(
            set(Application.objects.values_list('name', flat=True)),
            {'HRM', 'CRM', 'DIALER', 'PROJECT'},
        )
        application.refresh_from_db()
        self.assertEqual(application.description, 'Production configuration')
        self.assertEqual(application.status, 'CONNECTED')
        self.assertEqual(application.base_url, 'https://crm.example.test')


class BootstrapAdminCommandTests(TestCase):
    def test_bootstrap_requires_credentials_when_no_superuser_exists(self):
        with patch.dict(os.environ, {
            'DJANGO_SUPERUSER_USERNAME': '',
            'DJANGO_SUPERUSER_EMAIL': '',
            'DJANGO_SUPERUSER_PASSWORD': '',
        }):
            with self.assertRaisesMessage(CommandError, 'No superuser exists'):
                call_command('bootstrap_admin')

        self.assertFalse(get_user_model().objects.filter(is_superuser=True).exists())

    def test_bootstrap_creates_superuser_once_without_resetting_password(self):
        bootstrap_credentials = {
            'DJANGO_SUPERUSER_USERNAME': 'first-admin',
            'DJANGO_SUPERUSER_EMAIL': 'first-admin@example.test',
            'DJANGO_SUPERUSER_PASSWORD': 'Very-Secure-First-Login-942!',
        }
        with patch.dict(os.environ, bootstrap_credentials):
            call_command('bootstrap_admin')

        bootstrap_credentials['DJANGO_SUPERUSER_PASSWORD'] = 'Changed-After-Initial-Run-347!'
        with patch.dict(os.environ, bootstrap_credentials):
            call_command('bootstrap_admin')

        admins = get_user_model().objects.filter(is_superuser=True)
        self.assertEqual(admins.count(), 1)
        admin = admins.get()
        self.assertEqual(admin.email, 'first-admin@example.test')
        self.assertTrue(admin.check_password('Very-Secure-First-Login-942!'))
        self.assertTrue(admin.is_superuser)
        self.assertEqual(
            admin.groups.filter(
                application_role__key='application_super_admin',
            ).count(),
            1,
        )
        self.assertEqual(
            RoleAuditLog.objects.filter(
                action='superuser_bootstrapped',
                target_user=admin,
            ).count(),
            1,
        )

    def test_bootstrap_does_not_modify_an_existing_superuser_or_password(self):
        admin = get_user_model().objects.create_superuser(
            username='existing-owner',
            email='existing-owner@example.test',
            password='Existing-Owner-Password-61!',
        )
        original_password = admin.password

        with patch.dict(os.environ, {
            'DJANGO_SUPERUSER_USERNAME': 'new-owner',
            'DJANGO_SUPERUSER_EMAIL': 'new-owner@example.test',
            'DJANGO_SUPERUSER_PASSWORD': 'New-Owner-Password-62!',
        }):
            call_command('bootstrap_admin')

        admin.refresh_from_db()
        self.assertEqual(admin.password, original_password)
        self.assertFalse(
            admin.groups.filter(application_role__isnull=False).exists()
        )
        self.assertEqual(
            get_user_model().objects.filter(is_superuser=True).count(),
            1,
        )


@override_settings(APPLICATION_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode())
class ApplicationConfigurationAPITests(TestCase):
    def setUp(self):
        self.application = Application.objects.create(
            name='HRM',
            api_key='initial-secret',
        )
        self.staff = get_user_model().objects.create_user(
            username='application-reader',
            password='test-password',
            is_staff=True,
        )
        assign_test_role(self.staff, 'application_admin')
        self.client = APIClient()

    def test_application_configuration_reads_require_authentication(self):
        response = self.client.get('/api/integrations/applications/')
        detail_response = self.client.get(
            f'/api/integrations/applications/{self.application.pk}/',
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(detail_response.status_code, 403)

    def test_authenticated_list_excludes_credential_values(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.get('/api/integrations/applications/')

        self.assertEqual(response.status_code, 200)
        application_data = response.data[0]
        for field in Application.CREDENTIAL_FIELDS:
            self.assertNotIn(field, application_data)
        self.assertTrue(application_data['credential_presence']['api_key'])

    def test_integration_status_does_not_claim_unverified_applications_are_connected(self):
        self.application.status = 'CONNECTED'
        self.application.save(update_fields=['status'])

        response = self.client.get('/api/integrations/status/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['connected_applications'], [])
        self.assertEqual(
            response.data['applications'],
            [{
                'id': self.application.pk,
                'name': 'HRM',
                'status': 'UNKNOWN',
                'verified': False,
            }],
        )

    def test_application_credentials_are_encrypted_at_rest(self):
        self.application.refresh_from_db()

        self.assertNotIn('initial-secret', self.application.api_key)
        self.assertEqual(decrypt_credential(self.application.api_key), 'initial-secret')
        self.assertEqual(self.application.get_credential('api_key'), 'initial-secret')

    def test_configuration_write_requires_staff_user(self):
        ordinary_staff = get_user_model().objects.create_user(
            username='ordinary-staff',
            password='test-password',
            is_staff=True,
        )
        self.client.force_authenticate(user=ordinary_staff)
        response = self.client.patch(
            f'/api/integrations/applications/{self.application.pk}/',
            {'base_url': 'https://hrm.example.test/api', 'request_timeout_ms': 8000},
            format='json',
        )

        self.assertEqual(response.status_code, 403)

    def test_staff_can_save_configuration_without_returning_secrets(self):
        from django.contrib.auth import get_user_model

        staff_user = get_user_model().objects.create_user(
            username='integration-admin',
            password='test-password',
            is_staff=True,
        )
        assign_test_role(staff_user, 'application_admin')
        self.client.force_authenticate(user=staff_user)
        response = self.client.patch(
            f'/api/integrations/applications/{self.application.pk}/',
            {
                'base_url': 'https://hrm.example.test/api',
                'request_timeout_ms': 8000,
                'client_secret': 'replacement-secret',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('client_secret', response.data)
        self.application.refresh_from_db()
        self.assertEqual(self.application.get_credential('client_secret'), 'replacement-secret')

    def test_serializer_rejects_credentials_without_encryption_key(self):
        with override_settings(APPLICATION_CREDENTIALS_ENCRYPTION_KEY=''):
            serializer = ApplicationSerializer(data={
                'name': 'CRM',
                'application_type': 'CRM',
                'api_key': 'secret',
            })
            self.assertFalse(serializer.is_valid())
            self.assertIn('credentials', serializer.errors)


@override_settings(APPLICATION_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode())
class ApplicationRegistrationAPITests(TestCase):
    def setUp(self):
        self.existing_application = Application.objects.create(name='HRM')
        user_model = get_user_model()
        self.admin = user_model.objects.create_user(
            username='registration-admin',
            password='test-password',
            is_staff=True,
        )
        self.super_admin = user_model.objects.create_user(
            username='registration-super-admin',
            password='test-password',
            is_staff=True,
        )
        assign_test_role(self.admin, 'application_admin')
        assign_test_role(self.super_admin, 'application_super_admin')
        self.client = APIClient()

    def application_data(self, **overrides):
        data = {
            'name': 'Accounting Platform',
            'application_type': 'CUSTOM',
            'base_url': 'https://accounting.example.test/api',
            'auth_type': 'API_KEY',
            'api_key': 'accounting-secret',
            'description': 'Accounting system integration.',
        }
        data.update(overrides)
        return data

    def test_application_admin_can_view_but_cannot_register_applications(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get('/api/integrations/applications/').status_code, 200)
        response = self.client.post(
            '/api/integrations/applications/',
            self.application_data(),
            format='json',
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Application.objects.filter(name='Accounting Platform').exists())

    def test_super_admin_can_register_application_and_secrets_are_hidden(self):
        self.client.force_authenticate(self.super_admin)
        response = self.client.post(
            '/api/integrations/applications/',
            self.application_data(),
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['name'], 'Accounting Platform')
        self.assertEqual(response.data['application_type'], 'CUSTOM')
        self.assertTrue(response.data['credential_presence']['api_key'])
        self.assertNotIn('api_key', response.data)
        application = Application.objects.get(name='Accounting Platform')
        self.assertNotIn('accounting-secret', application.api_key)
        self.assertEqual(application.get_credential('api_key'), 'accounting-secret')

    def test_super_admin_can_edit_registered_application_details(self):
        self.client.force_authenticate(self.super_admin)
        created = self.client.post(
            '/api/integrations/applications/',
            self.application_data(),
            format='json',
        )
        response = self.client.patch(
            f"/api/integrations/applications/{created.data['id']}/",
            {
                'name': 'Accounting Suite',
                'application_type': 'CRM',
                'description': 'Updated integration details.',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['name'], 'Accounting Suite')
        self.assertEqual(response.data['application_type'], 'CRM')
        self.assertEqual(response.data['description'], 'Updated integration details.')

    def test_duplicate_names_are_rejected_case_insensitively(self):
        self.client.force_authenticate(self.super_admin)
        response = self.client.post(
            '/api/integrations/applications/',
            self.application_data(name='hrm'),
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('name', response.data)
        self.assertEqual(Application.objects.filter(name__iexact='hrm').count(), 1)

    def test_invalid_urls_and_missing_authentication_credentials_are_rejected(self):
        self.client.force_authenticate(self.super_admin)
        invalid_url = self.client.post(
            '/api/integrations/applications/',
            self.application_data(base_url='ftp://accounting.example.test'),
            format='json',
        )
        missing_key = self.client.post(
            '/api/integrations/applications/',
            self.application_data(name='Missing Key', api_key=''),
            format='json',
        )

        self.assertEqual(invalid_url.status_code, 400)
        self.assertIn('base_url', invalid_url.data)
        self.assertEqual(missing_key.status_code, 400)
        self.assertIn('credentials', missing_key.data)
        self.assertFalse(Application.objects.filter(name='Missing Key').exists())

    def test_only_super_admin_can_delete_and_unreferenced_application_can_be_deleted(self):
        application = Application.objects.create(name='Unreferenced App')
        self.client.force_authenticate(self.admin)
        forbidden = self.client.delete(f'/api/integrations/applications/{application.pk}/')
        self.assertEqual(forbidden.status_code, 403)

        self.client.force_authenticate(self.super_admin)
        deleted = self.client.delete(f'/api/integrations/applications/{application.pk}/')
        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(Application.objects.filter(pk=application.pk).exists())

    def test_application_referenced_by_route_or_event_cannot_be_deleted(self):
        self.client.force_authenticate(self.super_admin)
        destination = Application.objects.create(name='Route Destination')
        routed = Application.objects.create(name='Routed App')
        EventDefinition.objects.create(
            source_application=routed,
            destination_application=destination,
            event_type='account.created',
        )
        route_response = self.client.delete(
            f'/api/integrations/applications/{routed.pk}/',
        )
        self.assertEqual(route_response.status_code, 409)

        event_source = Application.objects.create(name='Event Source')
        event_destination = Application.objects.create(name='Event Destination')
        IntegrationEvent.objects.create(
            source_application=event_source,
            destination_application=event_destination,
            event_type='account.updated',
            idempotency_key='application-delete-protection',
            payload={},
        )
        event_response = self.client.delete(
            f'/api/integrations/applications/{event_source.pk}/',
        )
        self.assertEqual(event_response.status_code, 409)

    def test_application_referenced_by_mapping_or_webhook_cannot_be_deleted(self):
        self.client.force_authenticate(self.super_admin)
        mapping_source = Application.objects.create(name='Mapping Source')
        mapping_destination = Application.objects.create(name='Mapping Destination')
        EntityMapping.objects.create(
            source_application=mapping_source,
            destination_application=mapping_destination,
            name='Contacts',
        )
        mapping_response = self.client.delete(
            f'/api/integrations/applications/{mapping_source.pk}/',
        )

        webhook_source = Application.objects.create(name='Webhook Source')
        WebhookEndpoint.objects.create(
            source_application=webhook_source,
            name='Webhook endpoint',
            target_url='https://hooks.example.test/events',
        )
        webhook_response = self.client.delete(
            f'/api/integrations/applications/{webhook_source.pk}/',
        )

        self.assertEqual(mapping_response.status_code, 409)
        self.assertEqual(webhook_response.status_code, 409)


class ConfigurationSessionAndCSRFFlowTests(TestCase):
    def setUp(self):
            self.application = Application.objects.create(name='HRM')
            self.staff = get_user_model().objects.create_user(
                username='configuration-staff',
                password='test-password',
                is_staff=True,
            )
            assign_test_role(self.staff, 'application_admin')

    def test_csrf_endpoint_sets_cookie_and_allows_frontend_origin(self):
            client = Client(enforce_csrf_checks=True)
            response = client.get(
                '/api/csrf/',
                HTTP_ORIGIN='http://localhost:5173',
            )

            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['csrfToken'])
            self.assertIn('csrftoken', response.cookies)
            self.assertEqual(response['Access-Control-Allow-Origin'], 'http://localhost:5173')
            self.assertEqual(response['Access-Control-Allow-Credentials'], 'true')

    def test_staff_session_and_csrf_token_authorize_configuration_patch(self):
            client = Client(enforce_csrf_checks=True)
            self.assertTrue(client.login(username='configuration-staff', password='test-password'))
            token_response = client.get('/api/csrf/')
            csrf_token = token_response.json()['csrfToken']

            response = client.patch(
                f'/api/integrations/applications/{self.application.pk}/',
                data='{"base_url":"https://hrm.example.test/api"}',
                content_type='application/json',
                HTTP_ORIGIN='http://localhost:5173',
                HTTP_X_CSRFTOKEN=csrf_token,
            )

            self.assertEqual(response.status_code, 200)
            self.application.refresh_from_db()
            self.assertEqual(self.application.base_url, 'https://hrm.example.test/api')


class ExternalAPIClientTests(SimpleTestCase):
    @override_settings(EXTERNAL_APPLICATION_APIS_ENABLED=False)
    def test_disabled_gate_prevents_outbound_request(self):
        session = Mock()
        application = SimpleNamespace(
            name='HRM',
            base_url='https://hrm.example.test/api',
            auth_type='NONE',
            request_timeout_ms=5000,
        )
        client = ApplicationHTTPClient(application, session=session)

        with self.assertRaises(ExternalAPIsDisabled):
            client.request('GET', 'documented-endpoint')

        session.request.assert_not_called()

    @override_settings(EXTERNAL_APPLICATION_APIS_ENABLED=True)
    def test_relative_endpoint_cannot_change_api_host(self):
        session = Mock()
        application = SimpleNamespace(
            name='HRM',
            base_url='https://hrm.example.test/api',
            auth_type='NONE',
            request_timeout_ms=5000,
        )
        client = ApplicationHTTPClient(application, session=session)

        with self.assertRaisesRegex(
            ApplicationConfigurationError,
            'must be relative to the configured base URL',
        ):
            client.request('GET', 'https://other.example.test/endpoint')

        session.request.assert_not_called()


@override_settings(APPLICATION_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode())
class AuthenticationProviderTests(TestCase):
    def setUp(self):
        self.application = Application.objects.create(
            name='CRM',
            base_url='https://crm.example.test/api',
            auth_type='API_KEY',
            api_key='test-api-key',
        )

    def test_api_key_provider_uses_explicit_header_through_registry(self):
        session = Mock()
        response = Mock(status_code=200, content=b'{}')
        response.json.return_value = {'accepted': True}
        session.request.return_value = response
        registry = AuthenticationProviderRegistry({
            self.application.pk: APIKeyAuthenticationProvider('X-Documented-Key'),
        })

        with override_settings(EXTERNAL_APPLICATION_APIS_ENABLED=True):
            client = ApplicationHTTPClient(
                self.application,
                session=session,
                auth_provider_registry=registry,
            )
            result = client.request('GET', 'documented-resource')

        self.assertEqual(result, {'accepted': True})
        session.request.assert_called_once_with(
            'GET',
            'https://crm.example.test/api/documented-resource',
            headers={'X-Documented-Key': 'test-api-key'},
            timeout=5.0,
        )

    def test_provider_registry_keeps_application_auth_independent(self):
        second_application = Application.objects.create(
            name='HRM',
            auth_type='API_KEY',
            api_key='another-test-key',
        )
        registry = AuthenticationProviderRegistry({
            self.application.pk: APIKeyAuthenticationProvider('X-CRM-Key'),
            second_application.pk: APIKeyAuthenticationProvider('X-HRM-Key'),
        })

        self.assertEqual(
            registry.provider_for(self.application).headers_for(self.application),
            {'X-CRM-Key': 'test-api-key'},
        )
        self.assertEqual(
            registry.provider_for(second_application).headers_for(second_application),
            {'X-HRM-Key': 'another-test-key'},
        )

    def test_bearer_provider_requires_a_configured_unexpired_token(self):
        self.application.auth_type = 'BEARER'
        self.application.access_token = 'test-access-token'
        self.application.access_token_expires_at = timezone.now() + timedelta(minutes=5)
        self.application.save(update_fields=['auth_type', 'access_token', 'access_token_expires_at'])

        provider = BearerTokenAuthenticationProvider()

        self.assertEqual(
            provider.headers_for(self.application),
            {'Authorization': 'Bearer test-access-token'},
        )
        self.application.access_token_expires_at = timezone.now() - timedelta(seconds=1)
        with self.assertRaises(AuthenticationProviderUnavailable):
            provider.headers_for(self.application)

    def test_bearer_provider_rejects_unknown_expiry_by_default(self):
        self.application.auth_type = 'BEARER'
        self.application.access_token = 'test-access-token'
        self.application.access_token_expires_at = None
        self.application.save(update_fields=['auth_type', 'access_token', 'access_token_expires_at'])

        with self.assertRaises(AuthenticationProviderUnavailable):
            BearerTokenAuthenticationProvider().headers_for(self.application)

    def test_oauth2_provider_refreshes_and_encrypts_tokens(self):
        self.application.auth_type = 'OAUTH2'
        self.application.access_token = 'expired-access-token'
        self.application.refresh_token = 'test-refresh-token'
        self.application.access_token_type = 'Bearer'
        self.application.access_token_expires_at = timezone.now() - timedelta(seconds=1)
        self.application.save(update_fields=[
            'auth_type',
            'access_token',
            'refresh_token',
            'access_token_type',
            'access_token_expires_at',
        ])
        refresher = Mock()
        refresher.refresh.return_value = OAuth2TokenSet(
            access_token='refreshed-access-token',
            token_type='Bearer',
            expires_at=timezone.now() + timedelta(hours=1),
            refresh_token='rotated-refresh-token',
        )

        headers = OAuth2AuthenticationProvider(refresher).headers_for(self.application)

        self.assertEqual(headers, {'Authorization': 'Bearer refreshed-access-token'})
        refresher.refresh.assert_called_once_with(self.application)
        self.application.refresh_from_db()
        self.assertTrue(is_encrypted_credential(self.application.access_token))
        self.assertTrue(is_encrypted_credential(self.application.refresh_token))
        serialized = ApplicationSerializer(self.application).data
        for field in ('access_token', 'refresh_token', 'access_token_type', 'access_token_expires_at'):
            self.assertNotIn(field, serialized)

    def test_oauth2_provider_fails_closed_without_a_documented_refresher(self):
        self.application.auth_type = 'OAUTH2'
        self.application.refresh_token = 'test-refresh-token'
        self.application.access_token_expires_at = timezone.now() - timedelta(seconds=1)
        self.application.save(update_fields=[
            'auth_type',
            'refresh_token',
            'access_token_expires_at',
        ])

        with self.assertRaises(AuthenticationProviderUnavailable):
            OAuth2AuthenticationProvider().headers_for(self.application)
