import uuid

from django.db import models

from integrations.models import Application


class EventDefinition(models.Model):
    class Status(models.TextChoices):
        ACTIVE = 'ACTIVE', 'Active'
        PAUSED = 'PAUSED', 'Paused'

    source_application = models.ForeignKey(
        Application,
        on_delete=models.PROTECT,
        related_name='outgoing_event_definitions',
    )
    destination_application = models.ForeignKey(
        Application,
        on_delete=models.PROTECT,
        related_name='incoming_event_definitions',
    )
    event_type = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    required_fields = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('event_type',)
        constraints = [
            models.UniqueConstraint(
                fields=('source_application', 'event_type'),
                name='unique_event_route_type',
            ),
        ]

    def __str__(self):
        return f'{self.event_type}: {self.source_application} -> {self.destination_application}'


class IntegrationEvent(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        PROCESSING = 'PROCESSING', 'Processing'
        PROCESSED = 'PROCESSED', 'Processed'
        FAILED = 'FAILED', 'Failed'

    definition = models.ForeignKey(
        EventDefinition,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='events',
    )
    source_application = models.ForeignKey(
        Application,
        on_delete=models.PROTECT,
        related_name='source_events',
    )
    destination_application = models.ForeignKey(
        Application,
        on_delete=models.PROTECT,
        related_name='destination_events',
    )
    event_type = models.CharField(max_length=180)
    idempotency_key = models.CharField(max_length=180)
    payload = models.JSONField()
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.PENDING,
    )
    retry_count = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    delivery_attempts = models.PositiveSmallIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    processing_started_at = models.DateTimeField(null=True, blank=True)
    processing_token = models.UUIDField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('-created_at',)
        constraints = [
            models.UniqueConstraint(
                fields=('source_application', 'idempotency_key'),
                name='unique_source_event_idempotency',
            ),
        ]
        indexes = [
            models.Index(fields=('status', 'created_at'), name='event_status_created_idx'),
            models.Index(
                fields=('status', 'next_retry_at', 'created_at'),
                name='event_status_retry_created_idx',
            ),
            models.Index(fields=('source_application', 'created_at'), name='event_source_created_idx'),
        ]

    def __str__(self):
        return f'{self.event_type} ({self.status})'


class EntityMapping(models.Model):
    source_application = models.ForeignKey(
        Application,
        on_delete=models.PROTECT,
        related_name='source_mappings',
    )
    destination_application = models.ForeignKey(
        Application,
        on_delete=models.PROTECT,
        related_name='destination_mappings',
    )
    name = models.CharField(max_length=160)
    field_mappings = models.JSONField(default=list)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('name',)
        constraints = [
            models.UniqueConstraint(
                fields=('source_application', 'destination_application', 'name'),
                name='unique_entity_mapping_name',
            ),
        ]

    def __str__(self):
        return self.name
