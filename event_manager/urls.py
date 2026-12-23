from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import EntityMappingViewSet, EventDefinitionViewSet, EventIngestView, IntegrationEventViewSet


router = DefaultRouter()
router.register('definitions', EventDefinitionViewSet, basename='event-definition')
router.register('events', IntegrationEventViewSet, basename='integration-event')
router.register('mappings', EntityMappingViewSet, basename='entity-mapping')

urlpatterns = [
    path('ingest/', EventIngestView.as_view(), name='event-ingest'),
    path('', include(router.urls)),
]
