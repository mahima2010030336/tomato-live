# Architecture

## Diagram
```mermaid
flowchart LR
  C[Customer] -->|orders, support| API[FastAPI]
  R[Restaurant] -->|status| API
  D[Rider] -->|pings, accept| API
  Pay[Mock payment] -->|signed webhook| API
  API --> DB[(SQLite)]
  API --> RD[(Redis)]
  W[Dispatch worker] --> RD
  W --> DB
  API -->|SSE| C
  API -->|tool call| G[Gemini]
```

## Data model
| Store | Name | Holds |
|---|---|---|
| SQLite | users | id, role, email, password hash, location, capacity, load |
| SQLite | orders | id, customer, restaurant, rider, status, total, drop point, paid, idempotency key, body hash, times |
| SQLite | offers | id, order, rider, status, expiry |
| SQLite | events | processed payment event ids |
| Redis | riders:geo, riders:seen | positions and last ping |
| Redis | q:dispatch | delayed queue of READY orders |
| Redis | rl:* | rate limit counters |

## Order flow
PLACED (paid by webhook) -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED, with cancellation before pickup.

## Concurrency
- A unique index allows one live offer per order.
- Capacity is reserved with `load = load + 1 WHERE load < capacity`.
- Accept requires a PENDING, unexpired offer, otherwise 409.

## Trade-offs
- SQLite keeps deployment simple but limits the app to one instance, and data can reset on restart.
- The worker runs inside the API process.
- Tracking polls once a second per subscriber.
- Nearest rider uses straight-line distance.
- To scale: Postgres, separate workers, Redis GEO keys split by city zone.
