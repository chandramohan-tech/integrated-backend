

# Create your models here.
from django.db import models
from django.core.validators import MaxValueValidator, MinValueValidator

from .credentials import decrypt_credential, encrypt_credential, is_encrypted_credential


class Application(models.Model):

    APPLICATION_CHOICES = [
        ('HRM', 'HRM'),
        ('CRM', 'CRM'),
        ('PROJECT', 'Project Management'),
        ('DIALER', 'Dialer'),
    ]

    APPLICATION_TYPE_CHOICES = [
        ('HRM', 'HRM'),
        ('CRM', 'CRM'),
        ('PROJECT', 'Project Management'),
        ('DIALER', 'Dialer'),
        ('CUSTOM', 'Custom'),
    ]

    AUTH_CHOICES = [
        ('NONE', 'No Authentication'),
        ('API_KEY', 'API Key'),
        ('BASIC', 'Basic Authentication'),
        ('BEARER', 'Bearer Token'),
        ('OAUTH2', 'OAuth 2.0'),
    ]

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('CONNECTED', 'Connected'),
        ('DISCONNECTED', 'Disconnected'),
        ('ERROR', 'Error'),
    ]

    name = models.CharField(max_length=100, unique=True)

    application_type = models.CharField(
        max_length=20,
        choices=APPLICATION_TYPE_CHOICES,
        default='CUSTOM',
    )

    base_url = models.URLField(
        blank=True,
        null=True
    )

    auth_type = models.CharField(
        max_length=20,
        choices=AUTH_CHOICES,
        default='NONE'
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='PENDING'
    )

    description = models.TextField(blank=True)

    api_key = models.TextField(blank=True, default='')
    client_id = models.TextField(blank=True, default='')
    client_secret = models.TextField(blank=True, default='')
    access_token = models.TextField(blank=True, default='')
    refresh_token = models.TextField(blank=True, default='')
    access_token_type = models.CharField(max_length=32, blank=True, default='')
    access_token_expires_at = models.DateTimeField(null=True, blank=True)
    request_timeout_ms = models.PositiveIntegerField(
        default=5000,
        validators=[MinValueValidator(500), MaxValueValidator(30000)]
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    CREDENTIAL_FIELDS = (
        'api_key',
        'client_id',
        'client_secret',
        'access_token',
        'refresh_token',
    )

    def save(self, *args, **kwargs):
        for field_name in self.CREDENTIAL_FIELDS:
            value = getattr(self, field_name)
            if value and not is_encrypted_credential(value):
                setattr(self, field_name, encrypt_credential(value))
        super().save(*args, **kwargs)

    def get_credential(self, field_name):
        if field_name not in self.CREDENTIAL_FIELDS:
            raise ValueError(f'{field_name} is not a supported credential field.')
        return decrypt_credential(getattr(self, field_name))

    def get_name_display(self):
        return dict(self.APPLICATION_CHOICES).get(self.name, self.name)

    def __str__(self):
        return self.get_name_display()