from django.contrib.admin.apps import AdminConfig
from django.contrib.admin.sites import NotRegistered


class ApplicationAdminConfig(AdminConfig):
    default_site = 'authentication.admin.ApplicationAdminSite'

    def ready(self):
        super().ready()
        from django.contrib import admin
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group

        for protected_model in (get_user_model(), Group):
            try:
                admin.site.unregister(protected_model)
            except NotRegistered:
                pass
