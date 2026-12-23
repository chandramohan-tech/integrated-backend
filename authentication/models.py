from django.db import models
from django.conf import settings
from django.contrib.auth.models import Group


APPLICATION_ROLE_CHOICES = (
    ('member', 'Member'),
    ('application_admin', 'Application Admin'),
    ('application_super_admin', 'Application Super Admin'),
)

APPLICATION_PERMISSION_DEFINITIONS = (
    ('app_dashboard_view', 'Can view the complete dashboard'),
    ('app_applications_view', 'Can view application configuration'),
    ('app_applications_manage', 'Can manage application configuration'),
    ('app_events_view', 'Can view integration events'),
    ('app_events_manage', 'Can manage event routes and ingestion'),
    ('app_events_retry', 'Can retry eligible failed events'),
    ('app_mappings_manage', 'Can manage entity mappings'),
    ('app_webhooks_view', 'Can view webhook configuration'),
    ('app_webhooks_manage', 'Can manage webhook configuration'),
    ('app_api_view', 'Can view API configuration'),
    ('app_logs_view', 'Can view integration logs'),
    ('app_monitoring_view', 'Can view system monitoring'),
    ('app_users_manage', 'Can manage application users'),
    ('app_roles_manage', 'Can manage application roles'),
    ('app_security_manage', 'Can manage platform security'),
    ('app_settings_manage', 'Can manage platform settings'),
    ('app_activity_view', 'Can view administrative activity logs'),
)


class ApplicationRole(models.Model):
    key = models.CharField(max_length=40, unique=True, choices=APPLICATION_ROLE_CHOICES)
    name = models.CharField(max_length=80, unique=True)
    group = models.OneToOneField(
        Group,
        on_delete=models.PROTECT,
        related_name='application_role',
    )

    class Meta:
        ordering = ('key',)
        permissions = APPLICATION_PERMISSION_DEFINITIONS

    def __str__(self):
        return self.name


class RoleAuditLog(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='application_role_actions',
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='application_role_changes',
    )
    action = models.CharField(max_length=40)
    changes = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ('-created_at', '-pk')

    def __str__(self):
        return f'{self.action} ({self.created_at:%Y-%m-%d %H:%M:%S})'
