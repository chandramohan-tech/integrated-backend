from django.contrib import admin

from .permissions import has_application_permission


class ApplicationAdminSite(admin.AdminSite):
    site_header = 'Aminoid Application Super Admin'
    site_title = 'Aminoid Super Admin'
    index_title = 'Platform administration'

    def has_permission(self, request):
        return has_application_permission(request.user, 'security.manage')

