from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from authentication.models import ApplicationRole, RoleAuditLog
from authentication.permissions import application_role_key
from authentication.serializers import _set_application_role


class Command(BaseCommand):
    help = (
        'Assign an application role to an existing account. '
        'Initial Super Admin assignment requires an active Django superuser.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--username', required=True)
        parser.add_argument(
            '--role',
            required=True,
            choices=('application_admin', 'application_super_admin'),
        )

    def handle(self, *args, **options):
        user_model = get_user_model()
        try:
            ApplicationRole.objects.get(key=options['role'])
        except ApplicationRole.DoesNotExist as error:
            raise CommandError('Application roles are not initialized; run migrations first.') from error

        with transaction.atomic():
            try:
                user = user_model.objects.select_for_update().get(
                    username=options['username'],
                )
            except user_model.DoesNotExist as error:
                raise CommandError('No account exists with the selected username.') from error

            if not user.is_active:
                raise CommandError('The selected account is inactive.')
            if options['role'] == 'application_super_admin' and not user.is_superuser:
                raise CommandError(
                    'Initial Application Super Admin assignment requires an existing Django superuser.'
                )

            previous_role = application_role_key(user) or 'member'
            if previous_role == options['role']:
                self.stdout.write('The selected account already has this application role.')
                return

            if previous_role == 'application_super_admin':
                active_super_admins = user_model.objects.select_for_update().filter(
                    is_active=True,
                    groups__application_role__key='application_super_admin',
                ).distinct()
                if active_super_admins.count() <= 1:
                    raise CommandError(
                        'The last active Application Super Admin cannot be demoted.'
                    )

            _set_application_role(user, options['role'])
            RoleAuditLog.objects.create(
                target_user=user,
                action='role_assigned_by_command',
                changes={
                    'role': {
                        'from': previous_role,
                        'to': options['role'],
                    },
                },
            )

        self.stdout.write(self.style.SUCCESS(
            f'Assigned {options["role"]} to the selected account.'
        ))
