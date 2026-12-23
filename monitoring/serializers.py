from rest_framework import serializers

from .models import IntegrationLog


class IntegrationLogSerializer(serializers.ModelSerializer):
    source = serializers.CharField(source='application.name', read_only=True, allow_null=True)
    type = serializers.CharField(source='event_type', read_only=True)
    time = serializers.DateTimeField(source='created_at', read_only=True)
    latency = serializers.IntegerField(source='duration_ms', read_only=True, allow_null=True)

    class Meta:
        model = IntegrationLog
        fields = (
            'id',
            'time',
            'source',
            'type',
            'destination',
            'status',
            'message',
            'http_status',
            'latency',
            'request_id',
        )
        read_only_fields = fields
