# Integration Hub backend

Set `DJANGO_SECRET_KEY` in the backend environment for deployments. When
`DJANGO_DEBUG` is false, Django refuses to start without it; the local debug
fallback is not suitable for deployment.

## Run and configure

The backend prefers `DATABASE_URL` or `MYSQL_URL`, and also accepts Railway's
`MYSQLHOST`, `MYSQLPORT`, `MYSQLUSER`, `MYSQLPASSWORD`, and `MYSQLDATABASE`
variables plus the legacy `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, and
`DB_PORT` variables. Production refuses to start on SQLite or another database
engine. Local development may use SQLite when no database variables are set.
Apply schema migrations and run checks from the backend repository root:

```powershell
& .\.venv\Scripts\python.exe manage.py migrate
& .\.venv\Scripts\python.exe manage.py check
& .\.venv\Scripts\python.exe manage.py test authentication event_manager integrations monitoring webhooks
```

Migrations create the installed apps' tables and relationships, and the role
data migration creates the built-in role/group/permission records without
assigning roles to existing users. `seed_initial_data` creates only missing
HRM, CRM, Dialer, and Project Management application rows; it does not overwrite
existing application settings.

Railway's `railway.json` runs `migrate --noinput`, `seed_initial_data`,
`bootstrap_admin`, and `collectstatic --noinput` before starting Gunicorn.
These commands are safe to repeat: migrations are applied only once, seeding
uses `get_or_create`, and administrator bootstrap leaves existing accounts and
passwords unchanged. On a fresh database, the environment-configured initial
Django superuser is also assigned the Application Super Admin role. If a
superuser already exists, bootstrap leaves its role and password unchanged;
assign a role to an existing account only through the explicit
`assign_application_role` command. No deployment command flushes or resets the
database.
Connect Railway to this backend repository with repository root `.`; the
`backend` directory name is the workspace folder, not a subdirectory inside
that repository.

Application API credentials and webhook signing secrets are encrypted before they
are stored in the database. Set `APPLICATION_CREDENTIALS_ENCRYPTION_KEY` in the
backend environment before saving either. Generate a Fernet key with:

```powershell
& .\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep a durable, backed-up copy of this key. Losing or changing it makes already
stored credentials unreadable. Never place secrets in source control or expose
them through frontend responses. Configuration write responses reveal only
whether a credential is present; values are write-only.

## Authentication provider architecture

`integrations.services.authentication` provides opt-in API-key, bearer-token,
and OAuth 2.0 providers. Providers are explicitly registered per application
record with `AuthenticationProviderRegistry` and supplied to
`ApplicationHTTPClient`; no provider is selected automatically from an
application name or its stored credentials. API-key providers require a
documentation-verified header name and do not put credentials in URLs. Bearer
providers reject expired tokens and, by default, tokens with unknown expiry.

OAuth 2.0 refresh is an interface, not a built-in HTTP flow. Implement a
documentation-specific `OAuth2TokenRefresher` only after the vendor's token
endpoint, request authentication, refresh behavior, and response format are
verified. It returns a normalized `OAuth2TokenSet`; the provider validates and
persists access/refresh tokens through the encrypted application model. Token
expiry and token type are internal metadata and are not returned by the
application serializer.

The current applications have no registered providers, no vendor-specific
token refresher, and no configured endpoint contract. The HTTP client continues
to fail closed without an explicitly supplied provider, and external API and
event-delivery gates remain disabled. Do not register or enable a provider until
its authentication details and any refresh concurrency requirements have been
documented and tested.

## Session authentication and configuration

The React app authenticates with the Django session API. A Django staff account is
required for the hub's staff-only APIs. Login is at `POST /api/auth/login/`,
current-session lookup at `GET /api/auth/session/`, and logout at
`DELETE /api/auth/session/`. Mutating requests use Django session authentication
and require a CSRF token from `GET /api/csrf/`, sent as `X-CSRFToken`.

In local development, open and use the React app at `http://localhost:5173`.
Vite proxies `/api/`, `/admin/`, and `/static/` to `http://127.0.0.1:8000` so
the browser's session and CSRF cookies stay on the frontend origin. Do not mix
`localhost` and `127.0.0.1` in browser navigation: cookies are host-specific.
The backend permits the configured development origins
`http://localhost:5173` and `http://127.0.0.1:5173`; production origins must be
added explicitly to both CORS and CSRF trusted-origin settings.

## API areas and operational limits

- Applications: `/api/integrations/applications/` and
  `/api/integrations/applications/<id>/`. Application Admins and Super Admins can
  view and update configurations; only Application Super Admins can register or
  delete application records. Deletion returns HTTP 409 while an application is
  referenced by event routes, mappings, webhook endpoints, or persisted events.
  Existing HRM, CRM, Project Management, and Dialer records are preserved.

Application records have a unique, user-defined name and an application type
(`HRM`, `CRM`, `PROJECT`, `DIALER`, or `CUSTOM`). Register a record with
`POST /api/integrations/applications/` using `name`, `application_type`,
`base_url`, `auth_type`, and optionally `description` plus the credentials for
the selected API Key, Bearer Token, or OAuth 2.0 method. Credentials remain
write-only in API responses and are encrypted with
`APPLICATION_CREDENTIALS_ENCRYPTION_KEY`. Registration stores configuration only;
it does not verify connectivity or enable a vendor-specific API adapter.
- Event definitions, persisted events, and entity mappings:
  `/api/events/definitions/`, `/api/events/events/`, and `/api/events/mappings/`.
  Event ingestion is at `/api/events/ingest/`. Idempotency keys are accepted;
  retries queue an event for the background processor. Delivery status, attempt
  counts, processing timestamps, and errors are stored on each event.
- Webhook endpoint configuration and delivery records:
  `/api/webhooks/endpoints/` and `/api/webhooks/deliveries/`. Inbound signed
  webhooks are received at `/api/webhooks/inbound/<token>/`. The UI's delivery
  test is a simulation and sends no outbound request; there is no delivery worker.
- Monitoring and audit-style integration logs:
  `/api/monitoring/summary/`, `/api/monitoring/logs/`, and
  `/api/monitoring/api-catalog/`. Host resource data and vendor health are
  reported as unavailable when not measured.
- Staff user, role/group, and permission catalog APIs are under
  `/api/auth/users/`, `/api/auth/roles/`, and `/api/auth/permissions/`.

## Event processor operation

The worker is a separate Django management-command process, so event processing
does not block an API request. Once destination API documentation is available,
implement and test the corresponding destination adapter before starting it:

```powershell
& .\.venv\Scripts\python.exe manage.py process_events --once
& .\.venv\Scripts\python.exe manage.py process_events --poll-interval 2 --batch-size 10
```

Both `ENABLE_EVENT_DELIVERY` and `ENABLE_EXTERNAL_APPLICATION_APIS` default to
`false`. The command refuses to run unless both gates are enabled and at least one
verified destination adapter is implemented. The current HRM, CRM, Project
Management, and Dialer adapters are deliberately unconfigured: no vendor endpoint,
HTTP method, payload format, authentication header, or success response has been
assumed. As a result, no event is claimed and no outbound HTTP request is made by
the current adapters. Do not enable either gate until documented adapter behavior
has been implemented and verified. Only mark an adapter's
`documentation_verified` flag true after its endpoint, request/response contract,
authentication behavior, and error classification have been implemented and tested
against that documentation.

The worker claims pending events under a database row lock, validates the active
route and required fields, applies one matching active field mapping (or passes
the original object through when none exists), then requires an explicit
destination confirmation before marking an event `PROCESSED`. Multiple active
mappings for the same source/destination pair fail safely as ambiguous.
Retryable adapter failures use bounded exponential backoff and stop at
`max_attempts`; permanent validation/configuration failures are marked `FAILED`.
Stale `PROCESSING` records become `FAILED` with an unknown-outcome message and
require destination reconciliation before a manual retry. The lease duration is
controlled by `EVENT_PROCESSING_LEASE_SECONDS` (default 300).
Adapter error messages stored on events must be sanitized and must never contain
credentials, signing secrets, authorization headers, or sensitive response bodies.

The event idempotency key is passed to the adapter interface for use only where a
vendor documents support for it. Without destination-side idempotency, a timeout
can leave delivery outcome uncertain; the worker does not claim exactly-once
delivery. Do not consider vendor integration or outbound webhook delivery
operational until the relevant documentation, credentials, adapters, and
delivery workers have been validated.
