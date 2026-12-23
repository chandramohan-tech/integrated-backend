from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, connection
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import generics
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.permissions import (
    ApiCatalogPermission,
    IntegrationLogPermission,
    MonitoringPermission,
)
from event_manager.models import EventDefinition, IntegrationEvent
from integrations.models import Application
from webhooks.models import WebhookDelivery, WebhookEndpoint

from .models import IntegrationLog
from .serializers import IntegrationLogSerializer


class IntegrationLogListView(generics.ListAPIView):
    serializer_class = IntegrationLogSerializer
    permission_classes = (IntegrationLogPermission,)

    def get_queryset(self):
        queryset = IntegrationLog.objects.select_related('application')
        source = self.request.query_params.get('source')
        log_status = self.request.query_params.get('status')
        event_type = self.request.query_params.get('event_type')
        if source:
            queryset = queryset.filter(application__name=source)
        if log_status:
            queryset = queryset.filter(status=log_status.upper())
        if event_type:
            queryset = queryset.filter(event_type__icontains=event_type)
        return queryset


class MonitoringSummaryView(APIView):
    permission_classes = (MonitoringPermission,)

    def get(self, request):
        now = timezone.now()
        since = now - timedelta(hours=24)
        database_available = True
        database_error = None
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1')
                cursor.fetchone()
        except DatabaseError as error:
            database_available = False
            database_error = error.__class__.__name__

        if not database_available:
            return Response({
                'generated_at': now,
                'database': {'available': False, 'error_type': database_error},
                'applications': None,
                'events_24h': None,
                'webhooks': None,
                'event_routes': None,
                'external_connectors_enabled': settings.EXTERNAL_APPLICATION_APIS_ENABLED,
                'resource_usage': None,
                'latency': None,
                'uptime': None,
            }, status=503)

        event_counts = IntegrationEvent.objects.filter(created_at__gte=since).aggregate(
            received=Count('id'),
            processing=Count('id', filter=Q(status=IntegrationEvent.Status.PROCESSING)),
            processed=Count('id', filter=Q(status=IntegrationEvent.Status.PROCESSED)),
            failed=Count('id', filter=Q(status=IntegrationEvent.Status.FAILED)),
            pending=Count('id', filter=Q(status=IntegrationEvent.Status.PENDING)),
        )
        app_status_counts = Application.objects.values('status').annotate(count=Count('id'))
        app_status = {row['status']: row['count'] for row in app_status_counts}

        return Response({
            'generated_at': now,
            'database': {
                'available': database_available,
                'error_type': database_error,
            },
            'applications': {
                'total': Application.objects.count(),
                'connected': app_status.get('CONNECTED', 0),
                'pending': app_status.get('PENDING', 0),
                'disconnected': app_status.get('DISCONNECTED', 0),
                'error': app_status.get('ERROR', 0),
            },
            'events_24h': {
                'received': event_counts['received'],
                'processing': event_counts['processing'],
                'processed': event_counts['processed'],
                'failed': event_counts['failed'],
                'pending': event_counts['pending'],
            },
            'webhooks': {
                'configured': WebhookEndpoint.objects.count(),
                'enabled': WebhookEndpoint.objects.filter(is_enabled=True).count(),
                'deliveries_24h': WebhookDelivery.objects.filter(created_at__gte=since).count(),
            },
            'event_routes': EventDefinition.objects.count(),
            'external_connectors_enabled': settings.EXTERNAL_APPLICATION_APIS_ENABLED,
            'resource_usage': None,
            'latency': None,
            'uptime': None,
        })


class ApiCatalogView(APIView):
    permission_classes = (ApiCatalogPermission,)

    def get(self, request):
        entries = [
            ('GET', '/api/csrf/', 'Issue a CSRF token for same-origin session requests.'),
            ('POST', '/api/auth/login/', 'Create a Django session using a Django account.'),
            ('GET', '/api/auth/session/', 'Read the current Django user session.'),
            ('DELETE', '/api/auth/session/', 'End the current Django session.'),
            ('GET', '/api/auth/me/', 'Read the current Django session, application role and permissions.'),
            ('GET', '/api/auth/users/', 'List application users; Super Admin only.'),
            ('POST', '/api/auth/users/', 'Create an Application Admin account; Super Admin only.'),
            ('PATCH', '/api/auth/users/{id}/', 'Update an account; Super Admin only.'),
            ('GET', '/api/auth/roles/', 'List fixed application roles and permissions; Super Admin only.'),
            ('GET', '/api/auth/activity/', 'List administrative account activity; Super Admin only.'),
            ('GET', '/api/integrations/applications/', 'List configured applications; Application Admin or Super Admin.'),
            ('POST', '/api/integrations/applications/', 'Register an application; Super Admin only.'),
            ('GET', '/api/integrations/applications/{id}/', 'Read an application configuration.'),
            ('PATCH', '/api/integrations/applications/{id}/', 'Update application details; Application Admin or Super Admin.'),
            ('DELETE', '/api/integrations/applications/{id}/', 'Delete an unreferenced application; Super Admin only.'),
            ('GET', '/api/events/definitions/', 'List configured event routes.'),
            ('POST', '/api/events/definitions/', 'Create an event route; staff only.'),
            ('GET', '/api/events/events/', 'List stored integration events.'),
            ('POST', '/api/events/ingest/', 'Queue an event using a configured active route; staff only.'),
            ('POST', '/api/events/events/{id}/retry/', 'Queue a retry for a failed event; staff only.'),
            ('GET', '/api/events/mappings/', 'List entity field mappings.'),
            ('POST', '/api/events/mappings/{id}/apply/', 'Apply a configured field mapping.'),
            ('GET', '/api/webhooks/endpoints/', 'List inbound webhook endpoints.'),
            ('POST', '/api/webhooks/endpoints/', 'Create an inbound webhook endpoint; staff only.'),
            ('POST', '/api/webhooks/endpoints/{id}/test/', 'Record a webhook delivery simulation; sends no request.'),
            ('GET', '/api/webhooks/deliveries/', 'List webhook delivery history.'),
            ('POST', '/api/webhooks/inbound/{token}/', 'Accept a signed inbound webhook event.'),
            ('GET', '/api/monitoring/logs/', 'List integration activity logs.'),
            ('GET', '/api/monitoring/summary/', 'Read live database and event-queue counts.'),
            ('GET', '/api/monitoring/api-catalog/', 'List this API catalog.'),
        ]
        return Response([
            {
                'id': f'{method.lower()}-{index}',
                'method': method,
                'path': path,
                'description': description,
                'status': 'Available',
                'latency': None,
                'rate': None,
                'timeout': None,
                'authentication': (
                    'HMAC-SHA256 signature' if '/inbound/' in path
                    else                     'Django session + application permission' if '/auth/login/' not in path and '/csrf/' not in path
                    else 'CSRF token'
                ),
                'enabled': True,
            }
            for index, (method, path, description) in enumerate(entries, start=1)
        ])
