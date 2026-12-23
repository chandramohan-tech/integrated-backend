from rest_framework.permissions import BasePermission

from .models import ApplicationRole


APPLICATION_PERMISSION_CODES = {
    'dashboard.view': 'app_dashboard_view',
    'applications.view': 'app_applications_view',
    'applications.manage': 'app_applications_manage',
    'events.view': 'app_events_view',
    'events.manage': 'app_events_manage',
    'events.retry': 'app_events_retry',
    'mappings.manage': 'app_mappings_manage',
    'webhooks.view': 'app_webhooks_view',
    'webhooks.manage': 'app_webhooks_manage',
    'api.view': 'app_api_view',
    'logs.view': 'app_logs_view',
    'monitoring.view': 'app_monitoring_view',
    'users.manage': 'app_users_manage',
    'roles.manage': 'app_roles_manage',
    'security.manage': 'app_security_manage',
    'settings.manage': 'app_settings_manage',
    'activity.view': 'app_activity_view',
}

ROLE_PERMISSION_MATRIX = {
    'member': frozenset(),
    'application_admin': frozenset({
        'dashboard.view',
        'applications.view',
        'applications.manage',
        'events.view',
        'events.manage',
        'events.retry',
        'mappings.manage',
        'webhooks.view',
        'webhooks.manage',
        'api.view',
        'logs.view',
        'monitoring.view',
    }),
    'application_super_admin': frozenset(APPLICATION_PERMISSION_CODES),
}


def has_application_permission(user, permission_key):
    codename = APPLICATION_PERMISSION_CODES.get(permission_key)
    if not codename or not getattr(user, 'is_authenticated', False) or not user.is_active:
        return False
    eligible_roles = [
        role_key for role_key, permissions in ROLE_PERMISSION_MATRIX.items()
        if permission_key in permissions
    ]
    return user.groups.filter(
        application_role__key__in=eligible_roles,
        permissions__content_type__app_label='authentication',
        permissions__codename=codename,
    ).exists()


def application_role_key(user):
    if not getattr(user, 'is_authenticated', False):
        return None
    role_keys = set(user.groups.filter(
        application_role__isnull=False,
    ).values_list('application_role__key', flat=True))
    if 'application_super_admin' in role_keys:
        return 'application_super_admin'
    if 'application_admin' in role_keys:
        return 'application_admin'
    if 'member' in role_keys:
        return 'member'
    return None


def application_role_name(user):
    role_key = application_role_key(user)
    if not role_key:
        role_key = 'member'
    return ApplicationRole.objects.filter(key=role_key).values_list(
        'name',
        flat=True,
    ).first() or 'Member'


def application_permissions(user):
    if not getattr(user, 'is_authenticated', False) or not user.is_active:
        return []
    roles = user.groups.filter(application_role__isnull=False).values_list(
        'application_role__key',
        flat=True,
    )
    role_permissions = set()
    for role_key in roles:
        role_permissions.update(ROLE_PERMISSION_MATRIX.get(role_key, ()))
    permission_codes = {
        APPLICATION_PERMISSION_CODES[key]
        for key in role_permissions
    }
    assigned_codes = set(user.groups.filter(
        application_role__key__in=roles,
        permissions__content_type__app_label='authentication',
        permissions__codename__in=permission_codes,
    ).values_list('permissions__codename', flat=True))
    return [
        key for key in sorted(role_permissions)
        if APPLICATION_PERMISSION_CODES[key] in assigned_codes
    ]


class HasApplicationPermission(BasePermission):
    permission_key = None

    def has_permission(self, request, view):
        return bool(self.permission_key) and has_application_permission(
            request.user,
            self.permission_key,
        )

    def has_object_permission(self, request, view, obj):
        return self.has_permission(request, view)


class ApplicationSuperAdminPermission(HasApplicationPermission):
    permission_key = 'users.manage'


class RoleManagementPermission(HasApplicationPermission):
    permission_key = 'roles.manage'


class ActivityLogPermission(HasApplicationPermission):
    permission_key = 'activity.view'


class ApplicationConfigurationPermission(BasePermission):
    def has_permission(self, request, view):
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            permission_key = 'applications.view'
        elif request.method == 'DELETE':
            permission_key = 'settings.manage'
        else:
            permission_key = 'applications.manage'
        return has_application_permission(request.user, permission_key)

    def has_object_permission(self, request, view, obj):
        return self.has_permission(request, view)


class ApplicationRegistrationPermission(BasePermission):
    def has_permission(self, request, view):
        permission_key = (
            'applications.view' if request.method in ('GET', 'HEAD', 'OPTIONS')
            else 'settings.manage'
        )
        return has_application_permission(request.user, permission_key)


class EventDefinitionPermission(BasePermission):
    def has_permission(self, request, view):
        permission_key = (
            'events.view' if request.method in ('GET', 'HEAD', 'OPTIONS')
            else 'events.manage'
        )
        return has_application_permission(request.user, permission_key)

    def has_object_permission(self, request, view, obj):
        return self.has_permission(request, view)


class IntegrationEventPermission(BasePermission):
    def has_permission(self, request, view):
        permission_key = 'events.view'
        if getattr(view, 'action', None) == 'retry':
            permission_key = 'events.retry'
        return has_application_permission(request.user, permission_key)

    def has_object_permission(self, request, view, obj):
        return self.has_permission(request, view)


class EntityMappingPermission(BasePermission):
    def has_permission(self, request, view):
        return has_application_permission(request.user, 'mappings.manage')

    def has_object_permission(self, request, view, obj):
        return self.has_permission(request, view)


class WebhookPermission(BasePermission):
    def has_permission(self, request, view):
        permission_key = (
            'webhooks.view' if request.method in ('GET', 'HEAD', 'OPTIONS')
            else 'webhooks.manage'
        )
        return has_application_permission(request.user, permission_key)

    def has_object_permission(self, request, view, obj):
        return self.has_permission(request, view)


class IntegrationLogPermission(HasApplicationPermission):
    permission_key = 'logs.view'


class MonitoringPermission(HasApplicationPermission):
    permission_key = 'monitoring.view'


class ApiCatalogPermission(HasApplicationPermission):
    permission_key = 'api.view'
