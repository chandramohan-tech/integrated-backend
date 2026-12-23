from .http_client import ApplicationHTTPClient


class ApplicationAPIService:
    application_name = None

    def __init__(self, application, client=None, **client_options):
        if self.application_name and application.name != self.application_name:
            raise ValueError(f'{self.__class__.__name__} cannot handle {application.name}.')
        self.application = application
        self.client = client or ApplicationHTTPClient(application, **client_options)

    def request(self, method, documented_endpoint, **kwargs):
        return self.client.request(method, documented_endpoint, **kwargs)


class HRMAPIService(ApplicationAPIService):
    application_name = 'HRM'


class CRMAPIService(ApplicationAPIService):
    application_name = 'CRM'


class ProjectManagementAPIService(ApplicationAPIService):
    application_name = 'PROJECT'


class DialerAPIService(ApplicationAPIService):
    application_name = 'DIALER'


_SERVICE_BY_APPLICATION = {
    'HRM': HRMAPIService,
    'CRM': CRMAPIService,
    'PROJECT': ProjectManagementAPIService,
    'DIALER': DialerAPIService,
}


def service_for(application, **client_options):
    service_class = _SERVICE_BY_APPLICATION.get(application.name)
    if service_class is None:
        raise ValueError(f'No API service is registered for {application.name}.')
    return service_class(application, **client_options)
