from django.db import migrations


ROLE_GROUPS = {
    'member': ('Member', 'Aminoid Member Role'),
    'application_admin': ('Application Admin', 'Aminoid Application Admin Role'),
    'application_super_admin': (
        'Application Super Admin',
        'Aminoid Application Super Admin Role',
    ),
}

PERMISSIONS = (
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

ADMIN_PERMISSION_CODES = {
    'app_dashboard_view',
    'app_applications_view',
    'app_applications_manage',
    'app_events_view',
    'app_events_manage',
    'app_events_retry',
    'app_mappings_manage',
    'app_webhooks_view',
    'app_webhooks_manage',
    'app_api_view',
    'app_logs_view',
    'app_monitoring_view',
}


def create_roles_and_permissions(apps, schema_editor):
    ApplicationRole = apps.get_model('authentication', 'ApplicationRole')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Group = apps.get_model('auth', 'Group')
    Permission = apps.get_model('auth', 'Permission')

    content_type, _ = ContentType.objects.get_or_create(
        app_label='authentication',
        model='applicationrole',
    )
    permission_objects = {}
    for codename, name in PERMISSIONS:
        permission_objects[codename], _ = Permission.objects.get_or_create(
            content_type=content_type,
            codename=codename,
            defaults={'name': name},
        )

    for role_key, (role_name, group_name) in ROLE_GROUPS.items():
        group, group_created = Group.objects.get_or_create(name=group_name)
        existing_role = ApplicationRole.objects.filter(key=role_key).first()
        if existing_role:
            if existing_role.group_id != group.pk:
                raise RuntimeError(
                    f'The {role_name} role is already linked to a different Django group.'
                )
            continue
        if not group_created and (
            group.permissions.exists() or group.user_set.exists()
        ):
            raise RuntimeError(
                f'The reserved group for {role_name} already contains settings or users; '
                'resolve the collision before migrating.'
            )
        ApplicationRole.objects.create(
            key=role_key,
            name=role_name,
            group_id=group.pk,
        )
        if role_key == 'member':
            granted_codes = set()
        elif role_key == 'application_admin':
            granted_codes = ADMIN_PERMISSION_CODES
        else:
            granted_codes = permission_objects.keys()
        group.permissions.set([
            permission_objects[codename]
            for codename in granted_codes
        ])


class Migration(migrations.Migration):

    dependencies = [
        ('authentication', '0001_initial'),
        ('contenttypes', '0002_remove_content_type_name'),
    ]

    operations = [
        migrations.RunPython(create_roles_and_permissions, migrations.RunPython.noop),
    ]
