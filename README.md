# Tomato Live

Order dispatch and live tracking backend (FastAPI, SQLite, Redis).

- Live: https://tomato-live-nd0r.onrender.com
- API docs: https://tomato-live-nd0r.onrender.com/docs
- Design: [ARCHITECTURE.md](ARCHITECTURE.md)

## Setup
    python3 -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    cp .env.example .env
    set -a; source .env; set +a
    uvicorn app.main:app

Tests: `pytest -q`. Load simulator: `python simulate.py http://localhost:8000`.

## Test logins
`POST /api/auth/login` returns a JWT. Seeded when `EVAL_HOOKS=1`. Demo use only.

| Role | Email | Password |
|---|---|---|
| customer | customer@demo.tomato | TomatoDemo123 |
| restaurant | restaurant@demo.tomato | TomatoDemo123 |
| rider | rider@demo.tomato | TomatoDemo123 |
| admin | admin@demo.tomato | TomatoDemo123 |

Restaurant id: `demo-restaurant`. Rider id: `demo-rider` (send a location ping to go online).

## Tracking
SSE: `GET /api/orders/:id/track` with a Bearer header or `?token=`.

## Feature status
| Item | Status |
|---|---|
| M1 auth and roles | Done |
| M2 state machine, idempotency | Done |
| M3 rider locations, offline after 60 s | Done (Redis GEO) |
| M4 dispatch with 30 s offers | Done |
| M5 live tracking and ETA | Done (straight-line distance estimate) |
| M6 signed payment webhook | Done |
| M7 AI support | Done (Gemini tool call, rule fallback); delay reasons at `/api/admin/delays` |
| G1 race tests | Done |
| G2 simulator | Done |
| Rate limiting | Partial: auth and support only |
| Route batching, surge | Not done |

## AI usage log
| Date | Tool | What it did |
|---|---|---|
| 25-27 Dec | Claude | Debugging: test failure, deployment, Gemini errors |


My part: created the repo, deployed on Render with Redis, configured the environment and ran the live checks.
