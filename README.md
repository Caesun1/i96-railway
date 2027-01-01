# I-96 Home Buyers — lead capture site

Live site: [https://www.i96homebuyers.com](https://www.i96homebuyers.com)

This repo is the marketing site plus the FastAPI lead-capture backend. The seller form posts to same-domain `/api/leads`. Each valid lead is saved in the durable store first, then written to Podio Seller Leads (app id `30585648`).

The Railway service `i96-railway` deploys by **direct upload**. It is not linked to GitHub, so merging a PR does **not** deploy the site.

## Lead form rules

Required:

- Name
- Property address
- **At least one** of phone or email

SMS consent is required only when a phone number is provided. The checkbox language is the existing 10DLC / TCPA consent text.

## What happens on submit

1. The API validates the lead.
2. The lead is written to the durable store (`pending`).
3. If Podio credentials are set, the backend writes the item to Podio, retrying with exponential backoff (`PODIO_MAX_ATTEMPTS`, default 3).
4. The visitor always gets a success response once the lead is stored, even if Podio is down.
5. If every Podio attempt fails, the error is logged and an email alert is sent to `ALERT_EMAIL_TO`. The lead stays in the store for admin resend.

Podio field mapping is unchanged:

- `title` ← name
- `property-address` ← address
- `seller-phone` ← phone (omitted when blank)
- `seller-email` ← email (omitted when blank)
- `stage-of-lead` ← `21`
- `lead-source` ← `9` (Website Form)
- `notes` ← condition / timeline (timeline still includes the SMS consent flag from the form)

## Durable storage

The previous SQLite file lived on the Railway container filesystem. That service currently has **no volume**, so `data.db` is wiped on redeploy.

Use one of these in production:

1. **Postgres (recommended).** Add a Railway Postgres plugin and set `DATABASE_URL` on `i96-railway` (the plugin usually injects this). The app uses Postgres whenever `DATABASE_URL` is set.
2. **SQLite on a volume.** Create a Railway volume mounted at `/data` and set `DB_PATH=/data/data.db`.

Local development uses SQLite at `./data.db` unless `DB_PATH` or `DATABASE_URL` is set.

## Environment variables

Set these on the Railway service. Do not commit real values.

| Variable | Required | Purpose |
|---|---|---|
| `PODIO_CLIENT_SECRET` | yes, for Podio | Podio OAuth client secret |
| `PODIO_APP_TOKEN` | yes, for Podio | Podio app token for Seller Leads |
| `PODIO_CLIENT_ID` | no | Override the existing Podio client id |
| `ADMIN_KEY` | yes | Admin API key. Send as header `X-Admin-Key`. Never put it in a query string. |
| `DATABASE_URL` | recommended | Postgres URL. When set, Postgres is the lead store. |
| `DB_PATH` | if using SQLite on Railway | Absolute path on a mounted volume, e.g. `/data/data.db` |
| `ALERT_EMAIL_TO` | yes, for alerts | Owner inbox for Podio-failure alerts |
| `ALERT_EMAIL_FROM` | yes, for alerts | From address verified with the email provider |
| `RESEND_API_KEY` | one provider | Resend API key |
| `SMTP_HOST` | one provider | SMTP host if not using Resend |
| `SMTP_PORT` | no | Default `587` |
| `SMTP_USER` | no | SMTP username |
| `SMTP_PASSWORD` | no | SMTP password |
| `SMTP_FROM` | no | Fallback from-address |
| `SMTP_USE_TLS` | no | Default `true` |
| `PODIO_MAX_ATTEMPTS` | no | Default `3` |
| `PODIO_RETRY_BASE_SECONDS` | no | Default `0.5` (then 1.0, 2.0, …) |
| `PODIO_TIMEOUT_SECONDS` | no | Default `15` |

`ADMIN_KEY`, `PODIO_CLIENT_SECRET`, and `PODIO_APP_TOKEN` are already set on the live Railway service. The new variables Ronnie must add are the durable-store setting (`DATABASE_URL` **or** volume + `DB_PATH`) and the alert settings (`ALERT_EMAIL_TO`, `ALERT_EMAIL_FROM`, plus `RESEND_API_KEY` or SMTP).

See `.env.example`.

## Admin: list and resend failed leads

Auth is header-only:

```bash
curl -sS https://www.i96homebuyers.com/api/admin/failed-leads \
  -H "X-Admin-Key: $ADMIN_KEY"
```

Resend one lead:

```bash
curl -sS -X POST https://www.i96homebuyers.com/api/admin/leads/123/resend \
  -H "X-Admin-Key: $ADMIN_KEY"
```

Or use the helper script (key still goes in the header):

```bash
ADMIN_KEY=... BASE_URL=https://www.i96homebuyers.com python scripts/admin_leads.py list-failed
ADMIN_KEY=... BASE_URL=https://www.i96homebuyers.com python scripts/admin_leads.py resend 123
```

`GET /api/leads` still lists every stored lead and now always requires `X-Admin-Key`.

Do **not** pass the key as `?admin_key=` or any other query parameter.

## Local run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env   # fill in values if you want Podio/alerts locally
export $(grep -v '^#' .env | xargs)  # optional
uvicorn api_server:app --host 0.0.0.0 --port 8000
```

Health check: `GET /api/health` reports `store` (`sqlite` or `postgres`) and whether Podio/alerts are configured.

## Tests

Tests mock Podio. They never create real Seller Leads items.

```bash
pip install -r requirements-dev.txt
pytest -q
```

Covered cases include phone-only, email-only, neither contact, Podio retry, owner alert, durable store, and admin header auth.

## Deploy (Railway direct upload — do not assume GitHub auto-deploy)

The `i96-railway` service is **not** connected to this GitHub repo. After the PR is merged (or from a local checkout of the desired commit):

1. In Railway project **i96-railway** → service **i96-railway** → **Variables**, keep the existing `ADMIN_KEY`, `PODIO_CLIENT_SECRET`, and `PODIO_APP_TOKEN`.
2. Add durable storage, using **one** option:
   - Add a Postgres database to the project and confirm `DATABASE_URL` is present on the web service, **or**
   - Add a volume mounted at `/data` and set `DB_PATH=/data/data.db`.
3. Add alert variables:
   - `ALERT_EMAIL_TO=Ronnie@i96homebuyers.com` (or the inbox that should get failures)
   - `ALERT_EMAIL_FROM=` a from-address verified in Resend or SMTP
   - `RESEND_API_KEY=` **or** `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD`
4. Deploy by direct upload from the project directory (this is how the service is deployed today):

   ```bash
   railway login
   railway link    # project i96-railway, service i96-railway, environment production
   railway up
   ```

   Equivalent: Railway dashboard → i96-railway → Deploy → upload this directory.

5. Confirm `https://www.i96homebuyers.com/api/health` shows `"ok": true` and `"store"` matching the durable backend you configured (`postgres`, or `sqlite` with a volume).
6. Confirm a request to `/api/admin/failed-leads` without `X-Admin-Key` returns 401.
7. Do **not** submit a real seller form just to test Podio. Use the mocked test suite, then watch Railway logs on the next real lead.

If you deploy SQLite **without** a volume or `DATABASE_URL`, fallback copies will still disappear on the next redeploy.
