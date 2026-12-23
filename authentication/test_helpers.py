from .models import ApplicationRole


def assign_test_role(user, role_key):
    role = ApplicationRole.objects.get(key=role_key)
    user.groups.add(role.group)
    if not user.is_superuser:
        user.is_staff = True
        user.save(update_fields=('is_staff',))
    return user
