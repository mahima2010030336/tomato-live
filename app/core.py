"""Config, database, auth and errors."""
import hashlib, hmac, os, sqlite3, time, uuid
from contextlib import contextmanager
import jwt, redis
from fastapi import Header, HTTPException, Query

JWT_SECRET = os.getenv("JWT_SECRET", "dev-only-change-me-32-bytes-minimum!!")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
OFFER_TTL = 30          # seconds a rider has to accept
OFFLINE_AFTER = 60      # seconds without a ping
RADIUS_KM = float(os.getenv("RADIUS_KM", "5"))

if os.getenv("REDIS_URL"):
    r = redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
else:                   # local/dev fallback: in-process Redis
    import fakeredis
    r = fakeredis.FakeRedis(decode_responses=True)

db = sqlite3.connect(os.getenv("DB_PATH", "tomato.db"), check_same_thread=False, isolation_level=None)
db.row_factory = sqlite3.Row
db.executescript("""
PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, role TEXT, email TEXT UNIQUE, pw TEXT,
  lat REAL, lng REAL, capacity INT DEFAULT 2, load INT DEFAULT 0 CHECK(load>=0 AND load<=capacity));
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, customer_id TEXT, restaurant_id TEXT, rider_id TEXT,
  status TEXT, total REAL, lat REAL, lng REAL, paid INT DEFAULT 0, idem TEXT, body_hash TEXT,
  created REAL, updated REAL, UNIQUE(customer_id, idem));
CREATE TABLE IF NOT EXISTS offers(id TEXT PRIMARY KEY, order_id TEXT, rider_id TEXT, status TEXT, expires REAL);
-- the database itself forbids two live offers for one order
CREATE UNIQUE INDEX IF NOT EXISTS one_live_offer ON offers(order_id) WHERE status IN ('PENDING','ACCEPTED');
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, at REAL);
""")

@contextmanager
def tx():
    """Write transaction. Never `await` inside one."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise

def one(sql, *a):
    return db.execute(sql, a).fetchone()

def new_id():
    return uuid.uuid4().hex

def hash_pw(pw, salt=None):
    salt = salt or os.urandom(16)
    return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()

def check_pw(pw, stored):
    return hmac.compare_digest(hash_pw(pw, bytes.fromhex(stored.split(":")[0])), stored)

def token(uid, role):
    return jwt.encode({"sub": uid, "role": role, "exp": int(time.time()) + 86400}, JWT_SECRET, "HS256")

def need(*roles):
    """Dependency: valid JWT with one of these roles (admin always allowed)."""
    def dep(authorization: str = Header(None), access_token: str = Query(None, alias="token")):
        raw = (authorization or "").removeprefix("Bearer ").strip() or access_token
        try:
            u = jwt.decode(raw or "", JWT_SECRET, algorithms=["HS256"])
        except jwt.PyJWTError:
            raise HTTPException(401, "missing or invalid token")
        if roles and u["role"] not in roles and u["role"] != "admin":
            raise HTTPException(403, "role not allowed")
        return u
    return dep
