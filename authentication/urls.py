from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .api_views import (
    ApplicationRoleViewSet,
    PermissionCatalogView,
    RoleAuditLogViewSet,
    UserViewSet,
)
from .views import SessionLoginView, SessionView


router = DefaultRouter()
router.register('users', UserViewSet, basename='auth-user')
router.register('roles', ApplicationRoleViewSet, basename='auth-role')
router.register('permissions', PermissionCatalogView, basename='auth-permission')
router.register('activity', RoleAuditLogViewSet, basename='auth-activity')

urlpatterns = [
    path('login/', SessionLoginView.as_view(), name='session-login'),
    path('session/', SessionView.as_view(), name='session'),
    path('me/', SessionView.as_view(), name='session-me'),
    path('', include(router.urls)),
]
