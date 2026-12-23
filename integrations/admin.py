from django.contrib import admin
from .models import Application


@admin.register(Application)
class ApplicationAdmin(admin.ModelAdmin):
    list_display = ('name', 'application_type', 'base_url', 'auth_type', 'status', 'request_timeout_ms')
    list_filter = ('application_type', 'status', 'auth_type')
    search_fields = ('name',)
    exclude = Application.CREDENTIAL_FIELDS