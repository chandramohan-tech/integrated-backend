from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


_CIPHERTEXT_PREFIX = 'fernet$'


def _fernet():
    key = getattr(settings, 'APPLICATION_CREDENTIALS_ENCRYPTION_KEY', '')
    if not key:
        raise ImproperlyConfigured(
            'Set APPLICATION_CREDENTIALS_ENCRYPTION_KEY before saving application credentials.'
        )
    try:
        return Fernet(key.encode('ascii'))
    except (UnicodeEncodeError, ValueError) as error:
        raise ImproperlyConfigured(
            'APPLICATION_CREDENTIALS_ENCRYPTION_KEY must be a valid Fernet key.'
        ) from error


def is_encrypted_credential(value):
    return isinstance(value, str) and value.startswith(_CIPHERTEXT_PREFIX)


def encrypt_credential(value):
    if not value:
        return ''
    token = _fernet().encrypt(str(value).encode('utf-8')).decode('ascii')
    return f'{_CIPHERTEXT_PREFIX}{token}'


def decrypt_credential(value):
    if not value:
        return ''
    if not is_encrypted_credential(value):
        raise ImproperlyConfigured('An application credential is stored without encryption.')
    try:
        token = value[len(_CIPHERTEXT_PREFIX):].encode('ascii')
        return _fernet().decrypt(token).decode('utf-8')
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as error:
        raise ImproperlyConfigured(
            'Unable to decrypt application credentials. Check the configured encryption key.'
        ) from error
