import asyncio, hashlib, hmac, json, math, os, random, sqlite3, time
from contextlib import asynccontextmanager
from typing import Literal, Optional
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteError
from .core import db, r, tx, one, new_id, need, token, hash_pw, check_pw, WEBHOOK_SECRET
from . import dispatch as d, support

def seed_demo():
    """Demo logins, recreated on every start because the database can reset."""
    if os.getenv("EVAL_HOOKS") != "1": return
    for role in ("customer", "restaurant", "rider", "admin"):
        db.execute("INSERT OR IGNORE INTO users(id,role,email,pw,lat,lng) VALUES(?,?,?,?,17.45,78.35)",
                   (f"demo-{role}", role, f"{role}@demo.tomato", hash_pw("TomatoDemo123")))

@asynccontextmanager
async def lifespan(app):
    seed_demo()
    task = asyncio.create_task(d.worker()) if os.getenv("WORKER", "1") == "1" else None
    yield
    if task: task.cancel()

app = FastAPI(title="Tomato Live", lifespan=lifespan)

def error(code, message):
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=code)

@app.exception_handler(StarletteError)
async def http_error(_, e): return error(e.status_code, e.detail)

@app.exception_handler(RequestValidationError)
async def invalid(_, e):
    return error(422, "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()))

def limit(key, n, window=60):
    k = f"rl:{key}:{int(time.time() // window)}"
    count = r.incr(k)
    r.expire(k, window)
    if count > n: raise HTTPException(429, "rate limit exceeded")

class Point(BaseModel):
    lat: float = Field(ge=-85, le=85)
    lng: float = Field(ge=-180, le=180)

class Register(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=8)
    role: Literal["customer", "restaurant", "rider", "admin"]
    location: Optional[Point] = None
    admin_key: Optional[str] = None

class Login(BaseModel):
    email: str
    password: str

class Item(BaseModel):
    name: str = "item"
    qty: int = Field(1, gt=0)
    price: float = Field(100, ge=0)

class NewOrder(BaseModel):
    restaurant_id: str
    items: list[Item] = [Item()]
    total: Optional[float] = Field(None, gt=0)
    location: Optional[Point] = None

class Status(BaseModel):
    status: Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]

class Actors(BaseModel):
    riders: int = Field(0, ge=0, le=500)
    restaurants: int = Field(0, ge=0, le=100)
    customers: int = Field(0, ge=0, le=500)
    near: Point
    rider_capacity: int = Field(2, ge=1, le=10)

class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    order_id: Optional[str] = None

def add_user(role, lat=None, lng=None, capacity=2, email=None, pw=None):
    uid = new_id()
    db.execute("INSERT INTO users(id,role,email,pw,lat,lng,capacity) VALUES(?,?,?,?,?,?,?)",
               (uid, role, email, pw, lat, lng, capacity))
    return {"id": uid, "token": token(uid, role)}

@app.get("/health")
def health(): return {"ok": True}

@app.post("/api/auth/register", status_code=201)
async def register(b: Register, req: Request):
    limit(f"auth:{req.client.host}", 30)
    if b.role == "admin" and (not os.getenv("ADMIN_KEY") or b.admin_key != os.getenv("ADMIN_KEY")):
        raise HTTPException(403, "admin_key required")
    if b.role == "restaurant" and not b.location:
        raise HTTPException(422, "restaurant needs a location")
    p = b.location
    try:
        return add_user(b.role, p and p.lat, p and p.lng, email=b.email, pw=hash_pw(b.password))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "email already registered")

@app.post("/api/auth/login")
async def login(b: Login, req: Request):
    limit(f"auth:{req.client.host}", 30)
    u = one("SELECT * FROM users WHERE email=?", b.email)
    if not u or not check_pw(b.password, u["pw"]): raise HTTPException(401, "bad credentials")
    return {"id": u["id"], "token": token(u["id"], u["role"])}

@app.post("/api/eval/actors")
async def actors(b: Actors):
    if os.getenv("EVAL_HOOKS") != "1": raise HTTPException(404, "not found")
    out = {"riders": [], "restaurants": [], "customers": []}
    spot = lambda: (b.near.lat + random.uniform(-.008, .008), b.near.lng + random.uniform(-.008, .008))
    for _ in range(b.riders):
        u = add_user("rider", capacity=b.rider_capacity)
        d.ping(u["id"], *spot())
        out["riders"].append({**u, "capacity": b.rider_capacity})
    for key, role, n in (("restaurants", "restaurant", b.restaurants), ("customers", "customer", b.customers)):
        out[key] = [add_user(role, *spot()) for _ in range(n)]
    return out

def view(o):
    keys = ("id", "status", "total", "customer_id", "restaurant_id", "rider_id")
    return {**{k: o[k] for k in keys}, "paid": bool(o["paid"]), "eta_seconds": support.eta_seconds(o)}

def get_for(order_id, u):
    o = one("SELECT * FROM orders WHERE id=?", order_id)
    if not o: raise HTTPException(404, "order not found")
    if u["role"] != "admin" and u["sub"] not in (o["customer_id"], o["restaurant_id"], o["rider_id"]):
        raise HTTPException(403, "not your order")
    return o

@app.post("/api/orders", status_code=201)
async def create(b: NewOrder, response: Response, u=Depends(need("customer")),
                 idempotency_key: str = Header(min_length=1, max_length=200)):
    digest = hashlib.sha256(b.model_dump_json().encode()).hexdigest()
    shop = one("SELECT * FROM users WHERE id=? AND role='restaurant'", b.restaurant_id)
    if not shop: raise HTTPException(404, "restaurant not found")
    me = one("SELECT * FROM users WHERE id=?", u["sub"])
    drop = b.location
    lat = drop.lat if drop else (me["lat"] if me and me["lat"] is not None else shop["lat"])
    lng = drop.lng if drop else (me["lng"] if me and me["lng"] is not None else shop["lng"])
    total = b.total or sum(i.qty * i.price for i in b.items)
    oid, now = new_id(), time.time()
    try:    # UNIQUE(customer_id, idem) makes retries safe, even in parallel
        db.execute("INSERT INTO orders(id,customer_id,restaurant_id,status,total,lat,lng,idem,body_hash,created,updated)"
                   " VALUES(?,?,?,'PLACED',?,?,?,?,?,?,?)",
                   (oid, u["sub"], b.restaurant_id, total, lat, lng, idempotency_key, digest, now, now))
    except sqlite3.IntegrityError:
        old = one("SELECT * FROM orders WHERE customer_id=? AND idem=?", u["sub"], idempotency_key)
        if old["body_hash"] != digest: raise HTTPException(409, "Idempotency-Key reused with a different body")
        response.status_code = 200
        return view(old)
    return view(one("SELECT * FROM orders WHERE id=?", oid))

@app.get("/api/orders/{order_id}")
async def read(order_id: str, u=Depends(need())):
    return view(get_for(order_id, u))

# new status: (allowed current statuses, roles)
RULES = {"ACCEPTED": (("PLACED",), ("restaurant",)), "READY": (("ACCEPTED",), ("restaurant",)),
         "PICKED_UP": (("READY",), ("rider",)), "DELIVERED": (("PICKED_UP",), ("rider",)),
         "CANCELLED": (("PLACED", "ACCEPTED", "READY"), ("customer", "restaurant"))}

@app.post("/api/orders/{order_id}/status")
async def set_status(order_id: str, b: Status, u=Depends(need())):
    o = get_for(order_id, u)
    sources, roles = RULES[b.status]
    if u["role"] != "admin":
        if u["role"] not in roles: raise HTTPException(403, "role cannot set this status")
        if b.status == "CANCELLED":     # customer: before acceptance; restaurant: before ready
            sources = ("PLACED",) if u["role"] == "customer" else ("PLACED", "ACCEPTED")
    if o["status"] not in sources: raise HTTPException(409, f"illegal transition {o['status']} -> {b.status}")
    if b.status == "ACCEPTED" and not o["paid"]: raise HTTPException(409, "payment not received")
    if b.status == "PICKED_UP" and not o["rider_id"]: raise HTTPException(409, "no rider assigned")
    with tx():
        # compare-and-set: fails if the status changed since we read it
        if not db.execute("UPDATE orders SET status=?, updated=? WHERE id=? AND status=?",
                          (b.status, time.time(), order_id, o["status"])).rowcount:
            raise HTTPException(409, "order changed, retry")
        if b.status in ("DELIVERED", "CANCELLED"):
            f = one("SELECT * FROM offers WHERE order_id=? AND status IN ('PENDING','ACCEPTED')", order_id)
            if f: d.release(f, b.status)
    if b.status == "READY": d.enqueue(order_id)
    return view(one("SELECT * FROM orders WHERE id=?", order_id))

def own_rider(rider_id, u):
    if u["role"] != "admin" and u["sub"] != rider_id: raise HTTPException(403, "not your rider id")

@app.post("/api/riders/{rider_id}/location")
async def location(rider_id: str, b: Point, u=Depends(need("rider"))):
    own_rider(rider_id, u)
    d.ping(rider_id, b.lat, b.lng)
    return {"ok": True}

@app.get("/api/riders/{rider_id}/offers")
async def offers(rider_id: str, u=Depends(need("rider"))):
    own_rider(rider_id, u)
    rows = db.execute("SELECT id,order_id FROM offers WHERE rider_id=? AND status='PENDING' AND expires>?",
                      (rider_id, time.time()))
    return {"offers": [{"offer_id": x["id"], "order_id": x["order_id"]} for x in rows]}

@app.post("/api/riders/{rider_id}/offers/{offer_id}/accept")
async def accept(rider_id: str, offer_id: str, u=Depends(need("rider"))):
    own_rider(rider_id, u)
    with tx():
        f = one("SELECT * FROM offers WHERE id=? AND rider_id=?", offer_id, rider_id)
        if not f: raise HTTPException(404, "offer not found")
        if f["status"] != "ACCEPTED":   # repeating a successful accept is fine
            if not db.execute("UPDATE offers SET status='ACCEPTED' WHERE id=? AND status='PENDING' AND expires>?",
                              (offer_id, time.time())).rowcount:
                raise HTTPException(409, "offer expired or closed")
            if not db.execute("UPDATE orders SET rider_id=?, updated=? WHERE id=? AND rider_id IS NULL AND status='READY'",
                              (rider_id, time.time(), f["order_id"])).rowcount:
                raise HTTPException(409, "order no longer available")
    return {"offer_id": offer_id, "order_id": f["order_id"], "status": "ACCEPTED"}

@app.get("/api/orders/{order_id}/track")
async def track(order_id: str, req: Request, u=Depends(need())):
    get_for(order_id, u)
    async def stream():
        last, beat = None, time.time()
        while not await req.is_disconnected():
            o = one("SELECT * FROM orders WHERE id=?", order_id)
            data = {"order_id": order_id, "status": o["status"],
                    "rider": d.position(o["rider_id"]) if o["rider_id"] else None,
                    "eta_seconds": support.eta_seconds(o)}
            if data != last:
                last = data
                yield f"event: update\ndata: {json.dumps(data)}\n\n"
            if o["status"] in ("DELIVERED", "CANCELLED"): return
            if time.time() - beat > 15:
                beat = time.time()
                yield ": keep-alive\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.post("/api/payments/webhook")
async def webhook(req: Request, x_signature: str = Header("")):
    raw = await req.body()
    try:
        parts = dict(p.split("=", 1) for p in x_signature.split(","))
        ts, sig = int(parts["t"]), parts["v1"]
        expected = hmac.new(WEBHOOK_SECRET.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
        valid = hmac.compare_digest(expected.encode(), sig.encode())
    except (KeyError, ValueError):
        valid = False
    if not valid: raise HTTPException(401, "bad signature")
    if abs(time.time() - ts) > 300: raise HTTPException(401, "stale timestamp")
    try:
        ev = json.loads(raw)
        event_id, kind = str(ev["id"]), ev["type"]
        oid, amount = str(ev["data"]["order_id"]), float(ev["data"]["amount"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(422, "malformed event")
    if kind != "payment.succeeded": return {"ignored": True}
    try:
        with tx():      # event record and payment commit together
            db.execute("INSERT INTO events VALUES(?,?)", (event_id, time.time()))
            o = one("SELECT * FROM orders WHERE id=?", oid)
            if not o: raise HTTPException(404, "order not found")
            if not math.isclose(amount, o["total"], abs_tol=0.01): raise HTTPException(422, "amount mismatch")
            db.execute("UPDATE orders SET paid=1, updated=? WHERE id=?", (time.time(), oid))
    except sqlite3.IntegrityError:
        return {"duplicate": True}
    return {"ok": True}

@app.post("/api/support/ask")
async def ask(b: Ask, u=Depends(need("customer"))):
    limit(f"support:{u['sub']}", 10)
    if b.order_id:
        o = get_for(b.order_id, u)
    else:
        o = one("SELECT * FROM orders WHERE customer_id=? ORDER BY created DESC LIMIT 1", u["sub"])
        if not o: raise HTTPException(404, "you have no orders")
    return await support.answer(b.question, o)

@app.get("/api/admin/delays")
async def delays(u=Depends(need("admin"))):
    rows = db.execute("SELECT * FROM orders WHERE status NOT IN ('DELIVERED','CANCELLED')")
    return {"orders": [{"order_id": o["id"], "status": o["status"], "reason": support.delay_reason(o)} for o in rows]}

from fastapi.responses import FileResponse

@app.get("/", include_in_schema=False)
def home():
    return FileResponse(os.path.join(os.path.dirname(__file__), "index.html"))
