from dataclasses import dataclass
from typing import Protocol

from integrations.services.applications import service_for


class DestinationDeliveryError(Exception):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


class DestinationNotConfigured(DestinationDeliveryError):
    pass


@dataclass(frozen=True)
class DeliveryConfirmation:
    confirmed: bool
    status_code: int | None = None
    detail: str = ''


class DestinationAdapter(Protocol):
    def deliver(self, *, event, payload, idempotency_key) -> DeliveryConfirmation:
        ...


class ApplicationDestinationAdapter:
    application_name = None
    documentation_verified = False

    def __init__(self, application):
        if self.application_name and application.name != self.application_name:
            raise ValueError(f'{self.__class__.__name__} cannot handle {application.name}.')
        self.application = application
        self.api_service = service_for(application)

    def deliver(self, *, event, payload, idempotency_key):
        raise DestinationNotConfigured(
            f'{self.application.get_name_display()} delivery is unavailable until its API documentation is configured.'
        )


class HRMDestinationAdapter(ApplicationDestinationAdapter):
    application_name = 'HRM'


class CRMDestinationAdapter(ApplicationDestinationAdapter):
    application_name = 'CRM'


class ProjectManagementDestinationAdapter(ApplicationDestinationAdapter):
    application_name = 'PROJECT'


class DialerDestinationAdapter(ApplicationDestinationAdapter):
    application_name = 'DIALER'


_ADAPTERS = {
    'HRM': HRMDestinationAdapter,
    'CRM': CRMDestinationAdapter,
    'PROJECT': ProjectManagementDestinationAdapter,
    'DIALER': DialerDestinationAdapter,
}


def configured_destination_names():
    return {
        name
        for name, adapter_class in _ADAPTERS.items()
        if adapter_class.documentation_verified
    }


def adapter_for(application):
    adapter_class = _ADAPTERS.get(application.name)
    if adapter_class is None:
        raise DestinationNotConfigured('No destination adapter is registered for this application.')
    return adapter_class(application)
