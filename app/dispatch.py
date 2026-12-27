"""Rider locations, delayed queue and offer logic."""
import asyncio, logging, sqlite3, time
from .core import db, r, tx, one, new_id, OFFER_TTL, OFFLINE_AFTER, RADIUS_KM

def ping(rider_id, lat, lng):
    # Redis only: no SQL write on the hot path
    p = r.pipeline()
    p.geoadd("riders:geo", (lng, lat, rider_id))
    p.zadd("riders:seen", {rider_id: time.time()})
    p.execute()

def position(rider_id):
    pos = r.geopos("riders:geo", rider_id)[0]
    return {"lat": pos[1], "lng": pos[0]} if pos else None

def online(rider_id):
    return (r.zscore("riders:seen", rider_id) or 0) > time.time() - OFFLINE_AFTER

def enqueue(order_id, delay=0):
    r.zadd("q:dispatch", {order_id: time.time() + delay})

def dispatch(order_id):
    """Offer a READY order to the nearest free rider. Returns the offer id or None."""
    o = one("SELECT * FROM orders WHERE id=?", order_id)
    if not o or o["status"] != "READY" or o["rider_id"]:
        return None
    shop = one("SELECT lat,lng FROM users WHERE id=?", o["restaurant_id"])
    nearby = r.geosearch("riders:geo", longitude=shop["lng"], latitude=shop["lat"],
                         radius=RADIUS_KM, unit="km", sort="ASC")
    # skip riders who recently missed or rejected this order
    tried = {x[0] for x in db.execute("SELECT rider_id FROM offers WHERE order_id=? AND expires>?",
                                      (order_id, time.time() - 90))}
    for rider in nearby:
        if rider in tried or not online(rider):
            continue
        try:
            with tx():
                # atomic capacity reservation: changes 0 rows when the rider is full
                if not db.execute("UPDATE users SET load=load+1 WHERE id=? AND load<capacity", (rider,)).rowcount:
                    continue
                offer = new_id()
                db.execute("INSERT INTO offers VALUES(?,?,?,'PENDING',?)",
                           (offer, order_id, rider, time.time() + OFFER_TTL))
            return offer
        except sqlite3.IntegrityError:
            return None     # someone else already offered this order; load rolled back
    enqueue(order_id, 2)    # nobody free: try again, never drop the order
    return None

def release(offer, new_status):
    """Close a live offer and free the slot exactly once. Call inside tx()."""
    if db.execute("UPDATE offers SET status=? WHERE id=? AND status IN ('PENDING','ACCEPTED')",
                  (new_status, offer["id"])).rowcount:
        db.execute("UPDATE users SET load=load-1 WHERE id=?", (offer["rider_id"],))

def expire():
    for f in db.execute("SELECT * FROM offers WHERE status='PENDING' AND expires<=?", (time.time(),)).fetchall():
        with tx():
            release(f, "EXPIRED")
        enqueue(f["order_id"])

def tick():
    expire()
    for oid in r.zrangebyscore("q:dispatch", 0, time.time(), start=0, num=200):
        if r.zrem("q:dispatch", oid):   # only one worker can claim a job
            try:
                dispatch(oid)
            except Exception:
                enqueue(oid, 2)
                raise

async def worker():
    for row in db.execute("SELECT id FROM orders WHERE status='READY' AND rider_id IS NULL").fetchall():
        enqueue(row["id"])              # recover after a restart
    while True:
        try:
            tick()
        except Exception:
            logging.exception("dispatch tick failed")
        await asyncio.sleep(0.25)
