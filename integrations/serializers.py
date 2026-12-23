from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured
from rest_framework import serializers

from .credentials import _fernet
from .models import Application


class ApplicationSerializer(serializers.ModelSerializer):
    application_type = serializers.ChoiceField(
        choices=Application.APPLICATION_TYPE_CHOICES,
    )
    credential_presence = serializers.SerializerMethodField()

    class Meta:
        model = Application
        fields = [
            'id',
            'name',
            'application_type',
            'base_url',
            'auth_type',
            'status',
            'description',
            'request_timeout_ms',
            'credential_presence',
            'api_key',
            'client_id',
            'client_secret',
            'access_token',
            'refresh_token',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'credential_presence', 'created_at', 'updated_at']
        extra_kwargs = {
            credential: {'write_only': True, 'required': False, 'allow_blank': True}
            for credential in Application.CREDENTIAL_FIELDS
        }
        extra_kwargs['name'] = {'required': True, 'max_length': 100}

    def get_credential_presence(self, instance):
        return {
            credential: bool(getattr(instance, credential))
            for credential in Application.CREDENTIAL_FIELDS
        }

    def validate_base_url(self, value):
        if value:
            parsed = urlparse(value)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                raise serializers.ValidationError('Use an absolute HTTP or HTTPS base URL.')
            if parsed.username or parsed.password:
                raise serializers.ValidationError('Do not include credentials in the API base URL.')
            try:
                parsed.port
            except ValueError as error:
                raise serializers.ValidationError('The API base URL contains an invalid port.') from error
        return value

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Application name is required.')
        duplicates = Application.objects.filter(name__iexact=value)
        if self.instance is not None:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError('An application with this name is already registered.')
        return value

    def validate_request_timeout_ms(self, value):
        if not 500 <= value <= 30000:
            raise serializers.ValidationError('Timeout must be between 500 and 30000 milliseconds.')
        return value

    def validate(self, attrs):
        if any(attrs.get(field) for field in Application.CREDENTIAL_FIELDS):
            try:
                _fernet()
            except ImproperlyConfigured as error:
                raise serializers.ValidationError({'credentials': str(error)}) from error

        auth_type = attrs.get(
            'auth_type',
            self.instance.auth_type if self.instance is not None else '',
        )
        credentials_submitted = any(field in attrs for field in Application.CREDENTIAL_FIELDS)
        must_validate_auth = self.instance is None or 'auth_type' in attrs or credentials_submitted

        if self.instance is None:
            if not attrs.get('base_url'):
                raise serializers.ValidationError({'base_url': 'API base URL is required.'})
            if auth_type not in ('API_KEY', 'BEARER', 'OAUTH2'):
                raise serializers.ValidationError({
                    'auth_type': 'Choose API Key, Bearer Token, or OAuth 2.0 authentication.'
                })

        if must_validate_auth:
            required_credentials = {
                'API_KEY': ('api_key',),
                'BEARER': ('access_token',),
                'OAUTH2': ('client_id', 'client_secret'),
            }.get(auth_type, ())
            missing = [
                field for field in required_credentials
                if not attrs.get(field, getattr(self.instance, field, '') if self.instance else '')
            ]
            if missing:
                raise serializers.ValidationError({
                    'credentials': f'Provide the required credential(s): {", ".join(missing)}.'
                })
        return attrs