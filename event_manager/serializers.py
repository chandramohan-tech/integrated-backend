from rest_framework import serializers

from integrations.models import Application

from .models import EntityMapping, EventDefinition, IntegrationEvent


class EventDefinitionSerializer(serializers.ModelSerializer):
    source = serializers.SlugRelatedField(
        slug_field='name',
        source='source_application',
        queryset=Application.objects.all(),
    )
    destination = serializers.SlugRelatedField(
        slug_field='name',
        source='destination_application',
        queryset=Application.objects.all(),
    )
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    event_count = serializers.IntegerField(read_only=True)
    last_triggered = serializers.DateTimeField(read_only=True)

    class Meta:
        model = EventDefinition
        fields = (
            'id',
            'event_type',
            'source',
            'destination',
            'description',
            'required_fields',
            'status',
            'status_label',
            'event_count',
            'last_triggered',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'event_count', 'last_triggered', 'created_at', 'updated_at')

    def validate_event_type(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Event type is required.')
        return value

    def validate_required_fields(self, value):
        if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
            raise serializers.ValidationError('Required fields must be a list of non-empty strings.')
        if len(set(value)) != len(value):
            raise serializers.ValidationError('Required fields must be unique.')
        return [item.strip() for item in value]

    def validate(self, attrs):
        source = attrs.get('source_application', getattr(self.instance, 'source_application', None))
        destination = attrs.get('destination_application', getattr(self.instance, 'destination_application', None))
        if source and destination and source.pk == destination.pk:
            raise serializers.ValidationError('Source and destination applications must be different.')
        return attrs


class EventIngestSerializer(serializers.Serializer):
    source = serializers.SlugRelatedField(slug_field='name', queryset=Application.objects.all())
    event_type = serializers.CharField(max_length=180)
    idempotency_key = serializers.CharField(max_length=180, trim_whitespace=True)
    payload = serializers.JSONField()

    def validate_event_type(self, value):
        if not value.strip():
            raise serializers.ValidationError('Event type is required.')
        return value.strip()

    def validate_idempotency_key(self, value):
        if not value:
            raise serializers.ValidationError('An idempotency key is required.')
        return value

    def validate_payload(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError('Event payload must be a JSON object.')
        return value


class IntegrationEventSerializer(serializers.ModelSerializer):
    source = serializers.CharField(source='source_application.name', read_only=True)
    destination = serializers.CharField(source='destination_application.name', read_only=True)
    error = serializers.CharField(source='error_message', read_only=True)
    attempts = serializers.IntegerField(source='retry_count', read_only=True)
    max = serializers.IntegerField(source='max_attempts', read_only=True)

    class Meta:
        model = IntegrationEvent
        fields = (
            'id',
            'event_type',
            'source',
            'destination',
            'idempotency_key',
            'payload',
            'status',
            'attempts',
            'max',
            'delivery_attempts',
            'error',
            'next_retry_at',
            'processing_started_at',
            'created_at',
            'updated_at',
            'processed_at',
        )
        read_only_fields = fields


class EntityMappingSerializer(serializers.ModelSerializer):
    source = serializers.SlugRelatedField(
        slug_field='name',
        source='source_application',
        queryset=Application.objects.all(),
    )
    destination = serializers.SlugRelatedField(
        slug_field='name',
        source='destination_application',
        queryset=Application.objects.all(),
    )

    class Meta:
        model = EntityMapping
        fields = (
            'id',
            'name',
            'source',
            'destination',
            'field_mappings',
            'is_active',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'created_at', 'updated_at')

    def validate_field_mappings(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError('Field mappings must be a list.')
        seen_sources = set()
        seen_destinations = set()
        allowed_transforms = {'None', 'Trim', 'Lowercase', 'Uppercase', 'Number', 'ISO Date'}
        for item in value:
            if not isinstance(item, dict):
                raise serializers.ValidationError('Each mapping must be an object.')
            source_field = item.get('src') or item.get('source_field')
            destination_field = item.get('dst') or item.get('destination_field')
            transform = item.get('transform', 'None')
            if not isinstance(source_field, str) or not source_field.strip():
                raise serializers.ValidationError('Each mapping needs a source field name.')
            if not isinstance(destination_field, str) or not destination_field.strip():
                raise serializers.ValidationError('Each mapping needs a destination field name.')
            if not isinstance(transform, str) or transform not in allowed_transforms:
                raise serializers.ValidationError(f'Unsupported mapping transform: {transform}.')
            required = item.get('required', False)
            if not isinstance(required, bool):
                raise serializers.ValidationError('The required mapping flag must be a boolean.')
            if source_field in seen_sources or destination_field in seen_destinations:
                raise serializers.ValidationError('Source and destination fields may appear only once per mapping set.')
            seen_sources.add(source_field)
            seen_destinations.add(destination_field)
        return value

    def validate(self, attrs):
        source = attrs.get('source_application', getattr(self.instance, 'source_application', None))
        destination = attrs.get('destination_application', getattr(self.instance, 'destination_application', None))
        if source and destination and source.pk == destination.pk:
            raise serializers.ValidationError('Source and destination applications must be different.')
        return attrs
