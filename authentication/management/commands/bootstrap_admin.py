import os

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from authentication.models import ApplicationRole, RoleAuditLog
from authentication.serializers import _set_application_role


BOOTSTRAP_ENV_VARS = (
    "DJANGO_SUPERUSER_USERNAME",
    "DJANGO_SUPERUSER_EMAIL",
    "DJANGO_SUPERUSER_PASSWORD",
)


class Command(BaseCommand):
    help = "Create the initial Django superuser from environment variables, if needed."

    def handle(self, *args, **options):
        user_model = get_user_model()
        if user_model.objects.filter(is_superuser=True).exists():
            self.stdout.write("An existing superuser was found; leaving accounts unchanged.")
            return

        values = {name: os.getenv(name, "").strip() for name in BOOTSTRAP_ENV_VARS}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise CommandError(
                "No superuser exists. Set all of these Railway variables to bootstrap one: "
                + ", ".join(BOOTSTRAP_ENV_VARS)
                + ". Missing: "
                + ", ".join(missing)
                + "."
            )

        username = values["DJANGO_SUPERUSER_USERNAME"]
        email = values["DJANGO_SUPERUSER_EMAIL"]
        password = os.getenv("DJANGO_SUPERUSER_PASSWORD", "")
        if user_model.objects.filter(username=username).exists():
            raise CommandError(
                "The bootstrap username already belongs to a non-superuser account. "
                "Set DJANGO_SUPERUSER_USERNAME to a different username."
            )

        candidate = user_model(username=username, email=email)
        try:
            validate_password(password, user=candidate)
        except ValidationError as error:
            raise CommandError("The bootstrap password is too weak: " + " ".join(error.messages)) from error

        if not ApplicationRole.objects.filter(key='application_super_admin').exists():
            raise CommandError(
                'Application roles are not initialized; run migrations before bootstrapping an administrator.'
            )

        try:
            with transaction.atomic():
                user = user_model.objects.create_superuser(
                    username=username,
                    email=email,
                    password=password,
                )
                _set_application_role(user, 'application_super_admin')
                RoleAuditLog.objects.create(
                    target_user=user,
                    action='superuser_bootstrapped',
                    changes={
                        'username': user.get_username(),
                        'email': user.email,
                        'role': 'application_super_admin',
                    },
                )
        except IntegrityError:
            if not user_model.objects.filter(is_superuser=True).exists():
                raise
            self.stdout.write("A superuser was created concurrently; leaving accounts unchanged.")
            return

        self.stdout.write(self.style.SUCCESS("Initial Django superuser created."))
