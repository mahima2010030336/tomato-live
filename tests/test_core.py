import hashlib, hmac, json, os, time
os.environ.update(EVAL_HOOKS="1", WORKER="0", DB_PATH=":memory:")
from fastapi.testclient import TestClient
from app.main import app
from app.core import db, r, one, WEBHOOK_SECRET
from app import dispatch as d

c = TestClient(app)
H = lambda a: {"Authorization": f"Bearer {a['token']}"}

def setup(riders=2, capacity=1):
    r.flushall()
    for t in ("users", "orders", "offers", "events"): db.execute(f"DELETE FROM {t}")
    return c.post("/api/eval/actors", json={"riders": riders, "restaurants": 1, "customers": 1,
                  "near": {"lat": 17.45, "lng": 78.35}, "rider_capacity": capacity}).json()

def order(a, key):
    return c.post("/api/orders", json={"restaurant_id": a["restaurants"][0]["id"], "total": 250},
                  headers={**H(a["customers"][0]), "Idempotency-Key": key})

def pay(oid, event="e1", secret=WEBHOOK_SECRET):
    raw = json.dumps({"id": event, "type": "payment.succeeded", "data": {"order_id": oid, "amount": 250}})
    t = int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.{raw}".encode(), hashlib.sha256).hexdigest()
    return c.post("/api/payments/webhook", content=raw, headers={"X-Signature": f"t={t},v1={sig}"})

def status(oid, who, s):
    return c.post(f"/api/orders/{oid}/status", json={"status": s}, headers=H(who))

def ready(a, key):
    oid = order(a, key).json()["id"]
    pay(oid, key)
    for s in ("ACCEPTED", "READY"): assert status(oid, a["restaurants"][0], s).status_code == 200
    return oid

def test_idempotency_payment_and_state():
    a = setup()
    first, again = order(a, "k"), order(a, "k")
    assert (first.status_code, again.status_code) == (201, 200) and first.json()["id"] == again.json()["id"]
    oid, shop = first.json()["id"], a["restaurants"][0]
    assert status(oid, shop, "ACCEPTED").status_code == 409      # unpaid
    assert pay(oid, secret="forged").status_code == 401
    assert pay(oid).json() == {"ok": True}
    assert pay(oid).json() == {"duplicate": True}
    assert status(oid, shop, "READY").status_code == 409         # illegal jump

def test_one_offer_per_order_and_capacity():
    a = setup(riders=2, capacity=1)
    ids = [ready(a, f"k{i}") for i in range(3)]
    for _ in range(3):
        for oid in ids: d.dispatch(oid)
    assert db.execute("SELECT COUNT(*) FROM offers").fetchone()[0] == 2
    assert [x[0] for x in db.execute("SELECT load FROM users WHERE role='rider'")] == [1, 1]

def test_late_accept_rejected_and_reoffered():
    a = setup(riders=2)
    oid = ready(a, "k")
    first = d.dispatch(oid)
    old = one("SELECT rider_id FROM offers WHERE id=?", first)[0]
    db.execute("UPDATE offers SET expires=? WHERE id=?", (time.time() - 1, first))
    rider = next(x for x in a["riders"] if x["id"] == old)
    url = f"/api/riders/{old}/offers/{first}/accept"
    assert c.post(url, headers=H(rider)).status_code == 409
    d.tick()
    live = one("SELECT * FROM offers WHERE order_id=? AND status='PENDING'", oid)
    assert live["rider_id"] != old
    assert one("SELECT load FROM users WHERE id=?", old)[0] == 0

def test_status_guard():
    from app.support import invented_status
    for bad in ("It was delivered.", "Your order is Picked Up", "it's READY", "It was canceled"):
        assert invented_status(bad, "PLACED"), bad
    assert not invented_status("It is picked up and will be delivered soon.", "PICKED_UP")
