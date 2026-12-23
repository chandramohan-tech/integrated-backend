from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse
from rest_framework import serializers

from integrations.credentials import _fernet
from integrations.models import Application

from .models import WebhookDelivery, WebhookEndpoint


class WebhookEndpointSerializer(serializers.ModelSerializer):
    source = serializers.SlugRelatedField(
        slug_field='name',
        source='source_application',
        queryset=Application.objects.all(),
    )
    url = serializers.URLField(source='target_url', max_length=1000)
    events = serializers.ListField(
        child=serializers.CharField(max_length=180, allow_blank=False),
        source='event_types',
    )
    enabled = serializers.BooleanField(source='is_enabled', required=False)
    signing_secret = serializers.CharField(write_only=True, required=False, allow_blank=False)
    secret_configured = serializers.BooleanField(read_only=True)
    last_delivery = serializers.SerializerMethodField()
    inbound_url = serializers.SerializerMethodField()

    class Meta:
        model = WebhookEndpoint
        fields = (
            'id',
            'name',
            'source',
            'url',
            'method',
            'events',
            'enabled',
            'signing_secret',
            'secret_configured',
            'token',
            'inbound_url',
            'last_delivery',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'secret_configured', 'token', 'inbound_url', 'last_delivery', 'created_at', 'updated_at')

    def get_last_delivery(self, instance):
        delivery = instance.deliveries.order_by('-created_at').first()
        return delivery.created_at.isoformat() if delivery else None

    def get_inbound_url(self, instance):
        request = self.context.get('request')
        path = reverse('webhook-inbound', kwargs={'token': instance.token})
        return request.build_absolute_uri(path) if request else path

    def validate_events(self, value):
        if not value:
            raise serializers.ValidationError('Subscribe to at least one event type.')
        if len(set(value)) != len(value):
            raise serializers.ValidationError('Event subscriptions must be unique.')
        return [event.strip() for event in value]

    def validate_url(self, value):
        from urllib.parse import urlsplit

        parts = urlsplit(value)
        if parts.scheme not in {'http', 'https'} or not parts.hostname:
            raise serializers.ValidationError('Use an absolute HTTP or HTTPS destination URL.')
        if parts.username or parts.password:
            raise serializers.ValidationError('Do not embed credentials in the destination URL.')
        if settings.DEBUG is False and parts.scheme != 'https':
            raise serializers.ValidationError('Webhook destination URLs must use HTTPS outside debug mode.')
        return value

    def validate(self, attrs):
        try:
            _fernet()
        except ImproperlyConfigured as error:
            raise serializers.ValidationError({'signing_secret': str(error)}) from error
        return attrs

    def create(self, validated_data):
        secret = validated_data.pop('signing_secret', None)
        if not secret:
            from secrets import token_urlsafe

            secret = token_urlsafe(32)
        endpoint = WebhookEndpoint(**validated_data)
        endpoint.set_signing_secret(secret)
        endpoint.save()
        endpoint._one_time_signing_secret = secret
        return endpoint

    def update(self, instance, validated_data):
        secret = validated_data.pop('signing_secret', None)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if secret:
            instance.set_signing_secret(secret)
            instance._one_time_signing_secret = secret
        instance.save()
        return instance


class WebhookDeliverySerializer(serializers.ModelSerializer):
    endpoint_name = serializers.CharField(source='endpoint.name', read_only=True)
    event_type = serializers.CharField(source='event.event_type', read_only=True, allow_null=True)

    class Meta:
        model = WebhookDelivery
        fields = (
            'id',
            'endpoint',
            'endpoint_name',
            'event',
            'event_type',
            'status',
            'attempt_count',
            'response_status',
            'duration_ms',
            'error_message',
            'created_at',
            'completed_at',
        )
        read_only_fields = fields
