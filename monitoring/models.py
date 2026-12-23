from django.db import models

from integrations.models import Application


class IntegrationLog(models.Model):
    class Status(models.TextChoices):
        SUCCESS = 'SUCCESS', 'Success'
        WARNING = 'WARNING', 'Warning'
        FAILED = 'FAILED', 'Failed'

    application = models.ForeignKey(
        Application,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='integration_logs',
    )
    event_type = models.CharField(max_length=180, blank=True)
    destination = models.CharField(max_length=180, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices)
    message = models.CharField(max_length=500)
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        indexes = [
            models.Index(fields=('created_at',), name='integration_log_created_idx'),
            models.Index(fields=('status', 'created_at'), name='log_status_created_idx'),
            models.Index(fields=('application', 'created_at'), name='log_app_created_idx'),
        ]

    def __str__(self):
        return f'{self.status}: {self.event_type or "integration activity"}'
