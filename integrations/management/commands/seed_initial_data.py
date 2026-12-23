from django.core.management.base import BaseCommand

from integrations.models import Application


APPLICATIONS = {
    "HRM": "Human resources management integration.",
    "CRM": "Customer relationship management integration.",
    "PROJECT": "Project management integration.",
    "DIALER": "Dialer integration.",
}


class Command(BaseCommand):
    help = "Create the default application records without modifying existing configuration."

    def handle(self, *args, **options):
        created_count = 0
        for name, description in APPLICATIONS.items():
            _, created = Application.objects.get_or_create(
                name=name,
                defaults={
                    "application_type": name,
                    "description": description,
                },
            )
            created_count += int(created)

        self.stdout.write(
            self.style.SUCCESS(
                f"Initial application data is ready ({created_count} record(s) created)."
            )
        )
