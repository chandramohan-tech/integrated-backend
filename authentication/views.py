from django.contrib.auth import authenticate, login, logout
from django.contrib.auth import get_user_model
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .permissions import application_permissions, application_role_name


User = get_user_model()


def _serialize_user(user):
    return {
        'id': user.pk,
        'username': user.get_username(),
        'email': user.email,
        'name': user.get_full_name() or user.get_username(),
        'role': application_role_name(user),
        'permissions': application_permissions(user),
        'is_staff': user.is_staff,
    }


class SessionLoginView(APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)

    @method_decorator(csrf_protect)
    def post(self, request):
        identifier = request.data.get('email') or request.data.get('username') or ''
        password = request.data.get('password') or ''
        if not isinstance(identifier, str) or not isinstance(password, str) or not identifier or not password:
            return Response({'detail': 'Email/username and password are required.'}, status=400)

        identifier = identifier.strip()
        matching_users = User.objects.filter(email__iexact=identifier)
        if matching_users.count() > 1:
            return Response({'detail': 'This email is ambiguous; use your username.'}, status=400)
        username = matching_users.values_list('username', flat=True).first() or identifier
        user = authenticate(request=request, username=username, password=password)
        if user is None:
            return Response({'detail': 'Invalid username/email or password.'}, status=400)

        login(request, user)
        request.session.set_expiry(60 * 60 * 24 * 14 if request.data.get('remember') else 0)
        return Response({'user': _serialize_user(user)})


class SessionView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        return Response({'user': _serialize_user(request.user)})

    @method_decorator(csrf_protect)
    def delete(self, request):
        logout(request)
        return Response(status=204)
