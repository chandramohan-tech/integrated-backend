from django.db.models import Count, Max
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.permissions import (
    EntityMappingPermission,
    EventDefinitionPermission,
    IntegrationEventPermission,
)
from .models import EntityMapping, EventDefinition, IntegrationEvent
from .serializers import (
    EntityMappingSerializer,
    EventDefinitionSerializer,
    EventIngestSerializer,
    IntegrationEventSerializer,
)
from .services import RetryLimitReached, apply_mapping, ingest_event, retry_event


class EventDefinitionViewSet(viewsets.ModelViewSet):
    serializer_class = EventDefinitionSerializer
    permission_classes = (EventDefinitionPermission,)

    def get_queryset(self):
        return EventDefinition.objects.select_related(
            'source_application',
            'destination_application',
        ).annotate(
            event_count=Count('events'),
            last_triggered=Max('events__created_at'),
        )


class IntegrationEventViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = IntegrationEventSerializer
    permission_classes = (IntegrationEventPermission,)
    queryset = IntegrationEvent.objects.select_related(
        'source_application',
        'destination_application',
    )

    @action(detail=True, methods=('post',))
    def retry(self, request, pk=None):
        try:
            event = retry_event(pk)
        except IntegrationEvent.DoesNotExist as error:
            raise ValidationError({'detail': 'Event was not found.'}) from error
        except RetryLimitReached as error:
            return Response({'detail': str(error)}, status=status.HTTP_409_CONFLICT)
        return Response(IntegrationEventSerializer(event).data, status=status.HTTP_202_ACCEPTED)


class EventIngestView(APIView):
    permission_classes = (EventDefinitionPermission,)

    def post(self, request):
        serializer = EventIngestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        event, created = ingest_event(
            source_application=data['source'],
            event_type=data['event_type'],
            idempotency_key=data['idempotency_key'],
            payload=data['payload'],
        )
        return Response(
            {
                **IntegrationEventSerializer(event).data,
                'duplicate': not created,
            },
            status=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK,
        )


class EntityMappingViewSet(viewsets.ModelViewSet):
    serializer_class = EntityMappingSerializer
    permission_classes = (EntityMappingPermission,)
    queryset = EntityMapping.objects.select_related('source_application', 'destination_application')

    @action(detail=True, methods=('post',))
    def apply(self, request, pk=None):
        mapping = self.get_object()
        if not mapping.is_active:
            return Response({'detail': 'This mapping is inactive.'}, status=status.HTTP_409_CONFLICT)
        result = apply_mapping(mapping, request.data.get('payload'))
        return Response({'mapped_payload': result})
