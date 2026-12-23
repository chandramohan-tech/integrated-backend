import json

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, Client
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.test import APIClient

from .models import ApplicationRole, RoleAuditLog
from .test_helpers import assign_test_role


class DjangoSessionAuthenticationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='session-admin',
            email='admin@example.test',
            password='safe-test-password',
            is_staff=True,
        )
        assign_test_role(self.user, 'application_admin')
        self.client = Client(enforce_csrf_checks=True)

    def test_login_requires_csrf_and_establishes_a_staff_session(self):
        denied = self.client.post(
            '/api/auth/login/',
            data=json.dumps({'email': 'admin@example.test', 'password': 'safe-test-password'}),
            content_type='application/json',
        )
        self.assertEqual(denied.status_code, 403)

        token_response = self.client.get('/api/csrf/')
        self.assertEqual(token_response.status_code, 200)
        csrf_token = token_response.json()['csrfToken']
        response = self.client.post(
            '/api/auth/login/',
            data=json.dumps({'email': 'admin@example.test', 'password': 'safe-test-password'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('sessionid', self.client.cookies)
        session = self.client.get('/api/auth/session/')
        self.assertEqual(session.status_code, 200)
        self.assertTrue(session.json()['user']['is_staff'])
        self.assertEqual(session.json()['user']['role'], 'Application Admin')
        self.assertIn('dashboard.view', session.json()['user']['permissions'])

    def test_login_rejects_invalid_password(self):
        self.client.get('/api/csrf/')
        csrf_token = self.client.cookies['csrftoken'].value
        response = self.client.post(
            '/api/auth/login/',
            data=json.dumps({'email': 'admin@example.test', 'password': 'incorrect-password'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(response.status_code, 400)

    def test_login_accepts_username_in_email_field(self):
        self.client.get('/api/csrf/')
        csrf_token = self.client.cookies['csrftoken'].value
        response = self.client.post(
            '/api/auth/login/',
            data=json.dumps({'email': 'session-admin', 'password': 'safe-test-password'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['user']['username'], 'session-admin')

    def test_login_accepts_case_insensitive_email(self):
        self.client.get('/api/csrf/')
        csrf_token = self.client.cookies['csrftoken'].value
        response = self.client.post(
            '/api/auth/login/',
            data=json.dumps({'email': 'ADMIN@example.test', 'password': 'safe-test-password'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['user']['username'], 'session-admin')

    def test_existing_logout_endpoint_still_ends_the_session(self):
        self.client.get('/api/csrf/')
        csrf_token = self.client.cookies['csrftoken'].value
        self.client.post(
            '/api/auth/login/',
            data=json.dumps({'username': 'session-admin', 'password': 'safe-test-password'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        csrf_token = self.client.cookies['csrftoken'].value
        response = self.client.delete(
            '/api/auth/session/',
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(response.status_code, 204)
        self.assertIn(self.client.get('/api/auth/me/').status_code, (401, 403))


class ApplicationRoleManagementTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()
        self.super_admin = self.user_model.objects.create_superuser(
            username='platform-owner',
            email='owner@example.test',
            password='Existing-Super-Admin-Password-61!',
        )
        assign_test_role(self.super_admin, 'application_super_admin')
        self.admin = self.user_model.objects.create_user(
            username='operations-admin',
            email='operations@example.test',
            password='Regular-Admin-Password-83!',
            is_staff=True,
        )
        assign_test_role(self.admin, 'application_admin')
        self.client = APIClient()

    def test_super_admin_has_full_application_management_access(self):
        self.client.force_authenticate(self.super_admin)
        paths = (
            '/api/auth/users/',
            '/api/auth/roles/',
            '/api/auth/permissions/',
            '/api/auth/activity/',
            '/api/integrations/applications/',
            '/api/events/definitions/',
            '/api/events/events/',
            '/api/events/mappings/',
            '/api/webhooks/endpoints/',
            '/api/webhooks/deliveries/',
            '/api/monitoring/logs/',
            '/api/monitoring/summary/',
            '/api/monitoring/api-catalog/',
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
        roles = self.client.get('/api/auth/roles/').data
        super_admin_role = next(role for role in roles if role['key'] == 'application_super_admin')
        admin_role = next(role for role in roles if role['key'] == 'application_admin')
        self.assertIn('users.manage', super_admin_role['permissions'])
        self.assertNotIn('users.manage', admin_role['permissions'])

    def test_application_admin_has_operational_access_but_not_security_access(self):
        self.client.force_authenticate(self.admin)
        for path in (
            '/api/integrations/applications/',
            '/api/events/definitions/',
            '/api/events/events/',
            '/api/events/mappings/',
            '/api/webhooks/endpoints/',
            '/api/monitoring/logs/',
            '/api/monitoring/summary/',
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
        for path in (
            '/api/auth/users/',
            '/api/auth/roles/',
            '/api/auth/activity/',
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(
            self.client.delete('/api/integrations/applications/999/').status_code,
            403,
        )

    def test_anonymous_users_are_rejected_from_role_and_application_apis(self):
        for path in ('/api/auth/users/', '/api/integrations/applications/'):
            with self.subTest(path=path):
                self.assertIn(self.client.get(path).status_code, (401, 403))

    def test_existing_django_superuser_is_not_promoted_without_explicit_role_assignment(self):
        unassigned_superuser = self.user_model.objects.create_superuser(
            username='unassigned-owner',
            email='unassigned@example.test',
            password='Unassigned-Owner-Password-27!',
        )
        self.client.force_authenticate(unassigned_superuser)
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['user']['role'], 'Member')
        self.assertEqual(response.data['user']['permissions'], [])
        self.assertEqual(self.client.get('/api/integrations/applications/').status_code, 403)

    def test_django_admin_and_group_editing_are_restricted_to_application_role_apis(self):
        request = RequestFactory().get('/admin/')
        request.user = self.admin
        self.assertFalse(admin.site.has_permission(request))
        request.user = self.super_admin
        self.assertTrue(admin.site.has_permission(request))
        self.assertNotIn(self.user_model, admin.site._registry)
        from django.contrib.auth.models import Group
        self.assertNotIn(Group, admin.site._registry)

    def test_admin_cannot_create_or_modify_super_admin_accounts(self):
        self.client.force_authenticate(self.admin)
        create_response = self.client.post('/api/auth/users/', {
            'username': 'new-owner',
            'email': 'new-owner@example.test',
            'password': 'Strong-Unique-Password-73!',
            'role': 'application_super_admin',
        }, format='json')
        update_response = self.client.patch(
            f'/api/auth/users/{self.super_admin.pk}/',
            {'role': 'application_admin'},
            format='json',
        )
        self.assertEqual(create_response.status_code, 403)
        self.assertEqual(update_response.status_code, 403)
        self.super_admin.refresh_from_db()
        self.assertTrue(self.super_admin.is_active)
        self.assertEqual(
            self.super_admin.groups.filter(
                application_role__key='application_super_admin',
            ).count(),
            1,
        )

    def test_super_admin_can_create_an_application_admin_without_exposing_password(self):
        self.client.force_authenticate(self.super_admin)
        response = self.client.post('/api/auth/users/', {
            'username': 'new-operator',
            'email': 'new-operator@example.test',
            'first_name': 'New',
            'last_name': 'Operator',
            'password': 'Distinct-Account-Password-85!',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['role_key'], 'application_admin')
        self.assertNotIn('password', response.data)
        created = self.user_model.objects.get(username='new-operator')
        self.assertTrue(created.check_password('Distinct-Account-Password-85!'))
        self.assertFalse(created.is_superuser)

    def test_super_admin_cannot_create_another_super_admin_through_user_creation(self):
        self.client.force_authenticate(self.super_admin)
        response = self.client.post('/api/auth/users/', {
            'username': 'second-owner',
            'email': 'second-owner@example.test',
            'password': 'Distinct-Account-Password-85!',
            'role': 'application_super_admin',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.user_model.objects.filter(username='second-owner').exists())

    def test_inactive_admin_cannot_access_protected_apis(self):
        self.admin.is_active = False
        self.admin.save(update_fields=('is_active',))
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get('/api/integrations/applications/').status_code, 403)

    def test_last_active_super_admin_cannot_be_deactivated_or_demoted(self):
        self.client.force_authenticate(self.super_admin)
        deactivate = self.client.post(
            f'/api/auth/users/{self.super_admin.pk}/deactivate/',
            {},
            format='json',
        )
        demote = self.client.patch(
            f'/api/auth/users/{self.super_admin.pk}/',
            {'role': 'application_admin'},
            format='json',
        )
        self.assertEqual(deactivate.status_code, 400)
        self.assertEqual(demote.status_code, 400)
        self.super_admin.refresh_from_db()
        self.assertTrue(self.super_admin.is_active)
        self.assertEqual(
            self.super_admin.groups.filter(
                application_role__key='application_super_admin',
            ).count(),
            1,
        )

    def test_role_changes_are_recorded_in_super_admin_activity_log(self):
        self.client.force_authenticate(self.super_admin)
        response = self.client.patch(
            f'/api/auth/users/{self.admin.pk}/',
            {'role': 'member'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        log = RoleAuditLog.objects.get(
            actor=self.super_admin,
            target_user=self.admin,
            action='user_updated',
        )
        self.assertEqual(log.changes['role']['from'], 'application_admin')
        self.assertEqual(log.changes['role']['to'], 'member')
        activity = self.client.get('/api/auth/activity/')
        self.assertEqual(activity.status_code, 200)
        self.assertEqual(activity.data[0]['action'], 'user_updated')

    def test_admin_cannot_edit_the_application_role_permission_matrix(self):
        self.client.force_authenticate(self.admin)
        role_id = ApplicationRole.objects.get(key='application_admin').pk
        response = self.client.patch(
            f'/api/auth/roles/{role_id}/',
            {'permissions': []},
            format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_initial_super_admin_command_requires_an_existing_superuser_and_is_idempotent(self):
        ordinary_user = self.user_model.objects.create_user(
            username='not-a-superuser',
            password='Ordinary-User-Password-54!',
        )
        with self.assertRaises(CommandError):
            call_command(
                'assign_application_role',
                username=ordinary_user.username,
                role='application_super_admin',
            )

        self.super_admin.groups.remove(
            ApplicationRole.objects.get(key='application_super_admin').group,
        )
        original_password = self.super_admin.password
        call_command(
            'assign_application_role',
            username=self.super_admin.username,
            role='application_super_admin',
        )
        call_command(
            'assign_application_role',
            username=self.super_admin.username,
            role='application_super_admin',
        )
        self.super_admin.refresh_from_db()
        self.assertEqual(self.super_admin.password, original_password)
        self.assertEqual(
            self.super_admin.groups.filter(
                application_role__key='application_super_admin',
            ).count(),
            1,
        )
