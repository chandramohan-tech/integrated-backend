import logging
import time
from collections.abc import Mapping
from typing import Protocol
from urllib.parse import urljoin, urlsplit

import requests
from django.conf import settings


logger = logging.getLogger(__name__)


class ExternalAPIError(Exception):
    pass


class ExternalAPIsDisabled(ExternalAPIError):
    pass


class ApplicationConfigurationError(ExternalAPIError):
    pass


class AuthenticationProviderUnavailable(ExternalAPIError):
    pass


class InvalidExternalAPIResponse(ExternalAPIError):
    pass


class AuthenticationProvider(Protocol):
    def headers_for(self, application) -> Mapping[str, str]:
        ...


class AuthenticationProviderResolver(Protocol):
    def provider_for(self, application) -> AuthenticationProvider:
        ...


def validate_json_response(response):
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError as error:
        raise InvalidExternalAPIResponse('The external application returned invalid JSON.') from error


class ApplicationHTTPClient:
    def __init__(
        self,
        application,
        session=None,
        auth_provider: AuthenticationProvider | None = None,
        auth_provider_registry: AuthenticationProviderResolver | None = None,
        response_validator=None,
    ):
        if auth_provider is not None and auth_provider_registry is not None:
            raise ApplicationConfigurationError(
                'Configure either an authentication provider or a provider registry, not both.'
            )
        self.application = application
        self.session = session if session is not None else requests.Session()
        self.auth_provider = auth_provider
        self.auth_provider_registry = auth_provider_registry
        self.response_validator = response_validator or validate_json_response

    def _url_for(self, endpoint):
        base_url = self.application.base_url
        if not base_url:
            raise ApplicationConfigurationError('An API base URL has not been configured.')

        base = urlsplit(base_url)
        if base.scheme not in ('http', 'https') or not base.hostname or base.username or base.password:
            raise ApplicationConfigurationError('The API base URL must be an absolute HTTP or HTTPS URL.')
        try:
            base.port
        except ValueError as error:
            raise ApplicationConfigurationError('The API base URL contains an invalid port.') from error

        if not isinstance(endpoint, str) or not endpoint.strip():
            raise ApplicationConfigurationError('A documented relative endpoint path is required.')
        target = urlsplit(endpoint)
        if target.scheme or target.netloc or endpoint.startswith('//'):
            raise ApplicationConfigurationError('External API endpoints must be relative to the configured base URL.')

        url = urljoin(base_url.rstrip('/') + '/', endpoint.lstrip('/'))
        destination = urlsplit(url)
        if (destination.scheme, destination.netloc.lower()) != (base.scheme, base.netloc.lower()):
            raise ApplicationConfigurationError('The endpoint path cannot change the configured API host.')
        return url

    def _auth_headers(self):
        if self.application.auth_type == 'NONE':
            return {}
        provider = self.auth_provider
        if provider is None and self.auth_provider_registry is not None:
            provider = self.auth_provider_registry.provider_for(self.application)
        if provider is None:
            raise AuthenticationProviderUnavailable(
                'An authentication provider cannot be selected until the application API documentation is available.'
            )
        headers = provider.headers_for(self.application)
        if not isinstance(headers, Mapping) or any(
            not isinstance(name, str) or not isinstance(value, str)
            for name, value in headers.items()
        ):
            raise ApplicationConfigurationError('The authentication provider returned invalid headers.')
        return dict(headers)

    def request(self, method, endpoint, *, response_validator=None, **kwargs):
        if not settings.EXTERNAL_APPLICATION_APIS_ENABLED:
            raise ExternalAPIsDisabled(
                'External application API requests are disabled until documentation and credentials are configured.'
            )

        method = str(method).upper()
        if method not in {'GET', 'POST', 'PUT', 'PATCH', 'DELETE'}:
            raise ApplicationConfigurationError('The HTTP method is not supported.')

        timeout_ms = self.application.request_timeout_ms
        if not isinstance(timeout_ms, int) or not 500 <= timeout_ms <= 30000:
            raise ApplicationConfigurationError('Configure a request timeout between 500 and 30000 milliseconds.')

        url = self._url_for(endpoint)
        auth_headers = self._auth_headers()
        extra_headers = kwargs.pop('headers', {})
        if not isinstance(extra_headers, Mapping) or any(
            not isinstance(name, str) or not isinstance(value, str)
            for name, value in extra_headers.items()
        ):
            raise ApplicationConfigurationError('Request headers must be a mapping of strings.')
        request_headers = {**auth_headers, **extra_headers}
        start = time.monotonic()

        try:
            response = self.session.request(
                method,
                url,
                headers=request_headers,
                timeout=timeout_ms / 1000,
                **kwargs,
            )
            response.raise_for_status()
        except requests.Timeout as error:
            logger.warning(
                'External application request timed out',
                extra={'application': self.application.name, 'method': method},
            )
            raise ExternalAPIError('The external application request timed out.') from error
        except requests.HTTPError as error:
            status_code = error.response.status_code if error.response is not None else None
            logger.warning(
                'External application returned an HTTP error',
                extra={
                    'application': self.application.name,
                    'method': method,
                    'status_code': status_code,
                },
            )
            raise ExternalAPIError('The external application returned an HTTP error.') from error
        except requests.RequestException as error:
            logger.warning(
                'External application request failed',
                extra={'application': self.application.name, 'method': method},
            )
            raise ExternalAPIError('The external application request failed.') from error

        logger.info(
            'External application request completed',
            extra={
                'application': self.application.name,
                'method': method,
                'status_code': response.status_code,
                'elapsed_ms': round((time.monotonic() - start) * 1000),
            },
        )
        try:
            return (response_validator or self.response_validator)(response)
        except InvalidExternalAPIResponse:
            logger.warning(
                'External application returned an invalid response',
                extra={
                    'application': self.application.name,
                    'method': method,
                    'status_code': response.status_code,
                },
            )
            raise
