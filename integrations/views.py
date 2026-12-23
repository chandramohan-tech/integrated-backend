
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import generics
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError

from .models import Application
from .serializers import ApplicationSerializer
from authentication.permissions import (
    ApplicationConfigurationPermission,
    ApplicationRegistrationPermission,
)
from event_manager.models import EntityMapping, EventDefinition, IntegrationEvent
from webhooks.models import WebhookEndpoint


class PublicReadAdminWriteMixin:
    def get_permissions(self):
        return [ApplicationConfigurationPermission()]


# Integration Hub Status API
@api_view(['GET'])
def integration_status(request):
    applications = [
        {
            'id': application.pk,
            'name': application.get_name_display(),
            'status': 'UNKNOWN',
            'verified': False,
        }
        for application in Application.objects.order_by('pk')
    ]
    return Response({
        "success": True,
        "project": "Aminoid Integration Hub",
        "message": "Backend API is working. Application connection status is unverified.",
        "connected_applications": [],
        "applications": applications,
    })


# List all applications and create new applications
class ApplicationListCreateView(PublicReadAdminWriteMixin, generics.ListCreateAPIView):
    queryset = Application.objects.all()
    serializer_class = ApplicationSerializer

    def get_permissions(self):
        return [ApplicationRegistrationPermission()]


# Retrieve, update and delete an application
class ApplicationDetailView(PublicReadAdminWriteMixin, generics.RetrieveUpdateDestroyAPIView):
    queryset = Application.objects.all()
    serializer_class = ApplicationSerializer

    def destroy(self, request, *args, **kwargs):
        application = self.get_object()
        try:
            with transaction.atomic():
                application = Application.objects.select_for_update().get(pk=application.pk)
                route_reference = EventDefinition.objects.filter(
                    Q(source_application=application) | Q(destination_application=application)
                ).exists()
                mapping_reference = EntityMapping.objects.filter(
                    Q(source_application=application) | Q(destination_application=application)
                ).exists()
                webhook_reference = WebhookEndpoint.objects.filter(
                    source_application=application,
                ).exists()
                event_reference = IntegrationEvent.objects.filter(
                    Q(source_application=application) | Q(destination_application=application)
                ).exists()
                if route_reference or mapping_reference or webhook_reference or event_reference:
                    return Response(
                        {'detail': 'Cannot delete an application referenced by integration configurations or events.'},
                        status=409,
                    )
                application.delete()
        except ProtectedError:
            return Response(
                {'detail': 'Cannot delete an application while it is referenced by other records.'},
                status=409,
            )
        return Response(status=204)
