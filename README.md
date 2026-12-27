# Tomato Live: order dispatch and live tracking

FastAPI, SQLite (WAL) for durable state, Redis for GEO, the dispatch queue and rate limits. API docs at `/docs`.

## Run
    pip install -r requirements.txt
    EVAL_HOOKS=1 uvicorn app.main:app
    pytest -q
    python simulate.py http://localhost:8000

## Environment
| Name | Purpose |
|---|---|
| EVAL_HOOKS=1 | enables `/api/eval/actors` |
| WEBHOOK_SECRET | `whsec_aiopen_r2_test` |
| JWT_SECRET | long random string (required in production) |
| REDIS_URL | real Redis; without it an in-process fake is used |
| ADMIN_KEY | needed to register an admin |
| ANTHROPIC_API_KEY | optional; without it support answers come from rules |
| DB_PATH, RADIUS_KM | optional |

## Design
- Flow: `READY` puts the order on a delayed queue (Redis sorted set); a background worker offers it.
- One rider per order: partial unique index on live offers, plus `rider_id IS NULL` on accept.
- Capacity: `load = load + 1 WHERE load < capacity`, released only when a live offer closes.
- Late accept: the update requires `PENDING` and not expired, otherwise 409.
- Locations: Redis only (GEOADD and last-seen); silent riders are skipped after 60 s.
- Tracking: SSE at `GET /api/orders/:id/track` (Bearer header or `?token=`).
- Webhook: HMAC over the raw body, 300 s window, unique event id (repeats return `{"duplicate": true}`).

## Cancellation
Customer: while `PLACED`. Restaurant: `PLACED` or `ACCEPTED`. Admin: any time before pickup.

## Limits
Run one app instance: SQLite is local. To scale, move to Postgres, run workers separately and split Redis GEO keys by zone.
