"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from .views import csrf_token, health_check

urlpatterns = [
    path('healthz/', health_check, name='health-check'),
    path('admin/', admin.site.urls),
    path('api/csrf/', csrf_token, name='csrf-token'),
    path('api/auth/', include('authentication.urls')),
    path('api/integrations/', include('integrations.urls')),
    path('api/events/', include('event_manager.urls')),
    path('api/webhooks/', include('webhooks.urls')),
    path('api/monitoring/', include('monitoring.urls')),
]
