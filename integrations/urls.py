
from django.urls import path

from .views import (
    integration_status,
    ApplicationListCreateView,
    ApplicationDetailView
)

urlpatterns = [
    path('status/', integration_status, name='integration-status'),

    path(
        'applications/',
        ApplicationListCreateView.as_view(),
        name='application-list'
    ),

    path(
        'applications/<int:pk>/',
        ApplicationDetailView.as_view(),
        name='application-detail'
    ),
]
