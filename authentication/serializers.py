from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from .models import ApplicationRole, RoleAuditLog
from .permissions import (
    APPLICATION_PERMISSION_CODES,
    ROLE_PERMISSION_MATRIX,
    application_role_key,
    application_role_name,
)


User = get_user_model()


class UserSummarySerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()
    role_key = serializers.SerializerMethodField()
    active = serializers.BooleanField(source='is_active', read_only=True)
    last = serializers.DateTimeField(source='last_login', read_only=True, allow_null=True)
    created_at = serializers.DateTimeField(source='date_joined', read_only=True)

    class Meta:
        model = User
        fields = (
            'id',
            'username',
            'name',
            'first_name',
            'last_name',
            'email',
            'role',
            'role_key',
            'active',
            'last',
            'created_at',
        )
        read_only_fields = fields

    def get_name(self, user):
        return user.get_full_name() or user.get_username()

    def get_role_key(self, user):
        return application_role_key(user) or 'member'

    def get_role(self, user):
        return application_role_name(user)


class UserManagementSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150, required=False)
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=(('member', 'Member'),), required=False)
    active = serializers.BooleanField(required=False)
    password = serializers.CharField(write_only=True, required=False, trim_whitespace=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        role_choices = [('member', 'Member')]
        role_choices.extend(
            ApplicationRole.objects.order_by('key').values_list('key', 'name')
        )
        self.fields['role'].choices = role_choices
        if self.instance is None:
            self.fields['username'].required = True
            self.fields['email'].required = True
            self.fields['password'].required = True
            self.fields['role'].required = False

    def validate_email(self, value):
        if not value:
            return value
        existing = User.objects.filter(email__iexact=value)
        if self.instance is not None:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise serializers.ValidationError('A user with this email already exists.')
        return value

    def validate_username(self, value):
        existing = User.objects.filter(username__iexact=value)
        if self.instance is not None:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise serializers.ValidationError('A user with this username already exists.')
        return value

    def validate(self, attrs):
        if self.instance is None:
            if not attrs.get('email'):
                raise serializers.ValidationError({'email': 'Email is required.'})
            role_key = attrs.get('role', 'application_admin')
            if role_key != 'application_admin':
                raise serializers.ValidationError({
                    'role': 'New accounts can only be created as Application Admin accounts.'
                })
            candidate = User(
                username=attrs['username'],
                email=attrs.get('email', ''),
                first_name=attrs.get('first_name', ''),
                last_name=attrs.get('last_name', ''),
            )
            try:
                validate_password(attrs['password'], user=candidate)
            except DjangoValidationError as error:
                raise serializers.ValidationError({
                    'password': list(error.messages),
                }) from error
        elif 'password' in attrs or 'username' in attrs:
            raise serializers.ValidationError(
                'Password and username cannot be changed through this endpoint.'
            )
        return attrs

    def create(self, validated_data):
        actor = self.context['request'].user
        password = validated_data.pop('password')
        role_key = validated_data.pop('role', 'application_admin')
        active = validated_data.pop('active', True)
        with transaction.atomic():
            user = User.objects.create_user(
                password=password,
                is_active=active,
                is_staff=True,
                **validated_data,
            )
            _set_application_role(user, role_key)
            RoleAuditLog.objects.create(
                actor=actor,
                target_user=user,
                action='user_created',
                changes={
                    'username': user.get_username(),
                    'email': user.email,
                    'role': role_key,
                    'active': user.is_active,
                },
            )
        return user

    def update(self, instance, validated_data):
        actor = self.context['request'].user
        requested_role = validated_data.pop('role', None)
        requested_active = validated_data.pop('active', None)
        changes = {}

        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=instance.pk)
            old_role = application_role_key(user) or 'member'
            new_role = requested_role if requested_role is not None else old_role
            new_active = requested_active if requested_active is not None else user.is_active

            if user.is_active and old_role == 'application_super_admin' and (
                new_role != old_role or not new_active
            ):
                active_super_admins = User.objects.select_for_update().filter(
                    is_active=True,
                    groups__application_role__key='application_super_admin',
                ).distinct()
                if active_super_admins.count() <= 1:
                    raise serializers.ValidationError({
                        'detail': 'The last active Application Super Admin cannot be demoted or deactivated.'
                    })

            for field in ('first_name', 'last_name', 'email'):
                if field in validated_data:
                    old_value = getattr(user, field)
                    new_value = validated_data[field]
                    if old_value != new_value:
                        changes[field] = {'from': old_value, 'to': new_value}
                        setattr(user, field, new_value)

            if requested_active is not None and user.is_active != requested_active:
                changes['active'] = {'from': user.is_active, 'to': requested_active}
                user.is_active = requested_active

            if requested_role is not None and old_role != requested_role:
                changes['role'] = {'from': old_role, 'to': requested_role}
                _set_application_role(user, requested_role, save_user=False)
                if not user.is_superuser:
                    user.is_staff = requested_role != 'member'

            user.save()
            if changes:
                RoleAuditLog.objects.create(
                    actor=actor,
                    target_user=user,
                    action='user_updated',
                    changes=changes,
                )
        return user


def _set_application_role(user, role_key, save_user=True):
    app_roles = ApplicationRole.objects.select_related('group')
    role = None
    if role_key != 'member':
        role = app_roles.get(key=role_key)
    application_groups = [item.group for item in app_roles]
    if application_groups:
        user.groups.remove(*application_groups)
    if role is not None:
        user.groups.add(role.group)
    if save_user and not user.is_superuser:
        user.is_staff = role_key != 'member'
        user.save(update_fields=('is_staff',))


class ApplicationRoleSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(read_only=True)
    permissions = serializers.SerializerMethodField()
    built_in = serializers.SerializerMethodField()

    class Meta:
        model = ApplicationRole
        fields = ('id', 'key', 'name', 'permissions', 'built_in')
        read_only_fields = fields

    def get_permissions(self, role):
        keys = ROLE_PERMISSION_MATRIX.get(role.key, ())
        return [
            key for key in sorted(keys)
            if APPLICATION_PERMISSION_CODES[key] in role.group.permissions.values_list(
                'codename',
                flat=True,
            )
        ]

    def get_built_in(self, role):
        return True


class PermissionCatalogSerializer(serializers.Serializer):
    key = serializers.CharField()
    label = serializers.CharField()


class RoleAuditLogSerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()
    target_user = serializers.SerializerMethodField()

    class Meta:
        model = RoleAuditLog
        fields = ('id', 'actor', 'target_user', 'action', 'changes', 'created_at')
        read_only_fields = fields

    def get_actor(self, entry):
        return entry.actor.get_username() if entry.actor else 'System setup'

    def get_target_user(self, entry):
        return entry.target_user.get_username() if entry.target_user else None
