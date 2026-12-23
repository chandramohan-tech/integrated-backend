import hashlib
import hmac
import json
import logging

from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from event_manager.services import ingest_event
from authentication.permissions import WebhookPermission
from monitoring.models import IntegrationLog

from .models import WebhookDelivery, WebhookEndpoint
from .serializers import WebhookDeliverySerializer, WebhookEndpointSerializer


logger = logging.getLogger(__name__)


class WebhookEndpointViewSet(viewsets.ModelViewSet):
    queryset = WebhookEndpoint.objects.select_related('source_application').prefetch_related('deliveries')
    serializer_class = WebhookEndpointSerializer
    permission_classes = (WebhookPermission,)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        endpoint = serializer.save()
        data = self.get_serializer(endpoint).data
        data['signing_secret_once'] = getattr(endpoint, '_one_time_signing_secret', None)
        return Response(data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        endpoint = self.get_object()
        serializer = self.get_serializer(endpoint, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        endpoint = serializer.save()
        data = self.get_serializer(endpoint).data
        rotated_secret = getattr(endpoint, '_one_time_signing_secret', None)
        if rotated_secret:
            data['signing_secret_once'] = rotated_secret
        return Response(data)

    @action(detail=True, methods=('post',))
    def test(self, request, pk=None):
        endpoint = self.get_object()
        delivery = WebhookDelivery.objects.create(
            endpoint=endpoint,
            status=WebhookDelivery.Status.SIMULATED,
            attempt_count=0,
            error_message='Not sent: outbound webhook delivery is not enabled.',
            completed_at=timezone.now(),
        )
        IntegrationLog.objects.create(
            application=endpoint.source_application,
            event_type='webhook.test',
            destination=endpoint.name,
            status=IntegrationLog.Status.WARNING,
            message='Webhook test recorded as simulation; no network request was made.',
        )
        return Response(
            {
                **WebhookDeliverySerializer(delivery).data,
                'detail': 'Simulation only. No request was sent to the destination.',
            },
            status=status.HTTP_200_OK,
        )


class WebhookDeliveryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = WebhookDelivery.objects.select_related('endpoint', 'event')
    serializer_class = WebhookDeliverySerializer
    permission_classes = (WebhookPermission,)


class InboundWebhookView(APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)
    parser_classes = (JSONParser,)

    def post(self, request, token):
        endpoint = get_object_or_404(WebhookEndpoint, token=token, is_enabled=True)
        supplied = request.headers.get('X-Integration-Signature', '')
        if not supplied.startswith('sha256='):
            return Response({'detail': 'A valid webhook signature is required.'}, status=status.HTTP_401_UNAUTHORIZED)

        expected = hmac.new(
            endpoint.get_signing_secret().encode('utf-8'),
            request.body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(supplied[7:], expected):
            IntegrationLog.objects.create(
                application=endpoint.source_application,
                event_type='webhook.rejected',
                destination=endpoint.name,
                status=IntegrationLog.Status.FAILED,
                message='Inbound webhook rejected because its signature was invalid.',
                http_status=status.HTTP_401_UNAUTHORIZED,
            )
            return Response({'detail': 'A valid webhook signature is required.'}, status=status.HTTP_401_UNAUTHORIZED)

        try:
            payload = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return Response({'detail': 'Webhook body must be valid JSON.'}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(payload, dict):
            return Response({'detail': 'Webhook body must be a JSON object.'}, status=status.HTTP_400_BAD_REQUEST)

        event_type = payload.get('event_type')
        idempotency_key = request.headers.get('Idempotency-Key', '')
        if not isinstance(event_type, str) or event_type not in endpoint.event_types:
            return Response({'detail': 'The event type is not subscribed on this webhook.'}, status=status.HTTP_400_BAD_REQUEST)
        if not idempotency_key:
            return Response({'detail': 'The Idempotency-Key header is required.'}, status=status.HTTP_400_BAD_REQUEST)

        event, created = ingest_event(
            source_application=endpoint.source_application,
            event_type=event_type,
            idempotency_key=idempotency_key,
            payload=payload,
        )
        return Response(
            {'event_id': event.pk, 'status': event.status, 'duplicate': not created},
            status=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK,
        )
