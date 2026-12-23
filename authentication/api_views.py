from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from .models import ApplicationRole, RoleAuditLog
from .permissions import (
    APPLICATION_PERMISSION_CODES,
    ActivityLogPermission,
    RoleManagementPermission,
    ApplicationSuperAdminPermission,
)
from .serializers import (
    ApplicationRoleSerializer,
    PermissionCatalogSerializer,
    RoleAuditLogSerializer,
    UserManagementSerializer,
    UserSummarySerializer,
)


User = get_user_model()


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.prefetch_related(
        'groups__application_role',
        'groups__permissions',
    ).order_by('username')
    permission_classes = (ApplicationSuperAdminPermission,)
    http_method_names = ('get', 'post', 'patch', 'head', 'options')

    def get_serializer_class(self):
        if self.action in {
            'create',
            'update',
            'partial_update',
            'access',
            'activate',
            'deactivate',
        }:
            return UserManagementSerializer
        return UserSummarySerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(
            UserSummarySerializer(user).data,
            status=status.HTTP_201_CREATED,
        )

    def update_user(self, request, user, data):
        serializer = UserManagementSerializer(
            user,
            data=data,
            partial=True,
            context=self.get_serializer_context(),
        )
        serializer.is_valid(raise_exception=True)
        updated_user = serializer.save()
        return Response(UserSummarySerializer(updated_user).data)

    def partial_update(self, request, *args, **kwargs):
        return self.update_user(request, self.get_object(), request.data)

    @action(detail=True, methods=('patch',))
    def access(self, request, pk=None):
        return self.update_user(request, self.get_object(), request.data)

    @action(detail=True, methods=('post',))
    def activate(self, request, pk=None):
        return self.update_user(request, self.get_object(), {'active': True})

    @action(detail=True, methods=('post',))
    def deactivate(self, request, pk=None):
        return self.update_user(request, self.get_object(), {'active': False})


class ApplicationRoleViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ApplicationRole.objects.select_related('group').prefetch_related(
        'group__permissions',
    )
    serializer_class = ApplicationRoleSerializer
    permission_classes = (RoleManagementPermission,)


class PermissionCatalogView(viewsets.ViewSet):
    permission_classes = (RoleManagementPermission,)

    def list(self, request):
        permissions = Permission.objects.filter(
            content_type__app_label='authentication',
            codename__in=APPLICATION_PERMISSION_CODES.values(),
        ).select_related('content_type').order_by('codename')
        serializer = PermissionCatalogSerializer([
            {
                'key': key,
                'label': permission.name,
            }
            for key, codename in APPLICATION_PERMISSION_CODES.items()
            for permission in permissions
            if permission.codename == codename
        ], many=True)
        return Response(serializer.data)


class RoleAuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = RoleAuditLog.objects.select_related('actor', 'target_user')
    serializer_class = RoleAuditLogSerializer
    permission_classes = (ActivityLogPermission,)
