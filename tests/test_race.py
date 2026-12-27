"""Real parallelism: several processes race on one database file."""
import asyncio, multiprocessing as mp, os, time

WORKERS, RIDERS, ORDERS = 6, 5, 30

def load(path):
    os.environ.update(DB_PATH=path, WORKER="0")
    os.environ.pop("REDIS_URL", None)
    from app import core, dispatch, main
    return core, dispatch, main

def setup(path):
    core, _, _ = load(path)
    core.db.execute("INSERT INTO users(id,role,lat,lng) VALUES('shop','restaurant',17.45,78.35)")
    for i in range(RIDERS):
        core.db.execute("INSERT INTO users(id,role,capacity) VALUES(?,'rider',2)", (f"r{i}",))
    for i in range(ORDERS):
        core.db.execute("INSERT INTO orders(id,restaurant_id,status,lat,lng,updated) "
                        "VALUES(?,'shop','READY',17.45,78.35,?)", (f"o{i}", time.time()))

def dispatcher(path, gate):
    _, d, _ = load(path)
    for i in range(RIDERS):
        d.ping(f"r{i}", 17.45, 78.35)
    gate.wait()
    for i in range(ORDERS):
        d.dispatch(f"o{i}")

def accepter(path, gate):
    core, _, main = load(path)
    offers = core.db.execute("SELECT id,rider_id FROM offers WHERE status='PENDING'").fetchall()
    gate.wait()
    for f in offers:
        try:
            asyncio.run(main.accept(f["rider_id"], f["id"], {"sub": f["rider_id"], "role": "rider"}))
        except Exception as e:
            assert getattr(e, "status_code", None) == 409, e

def run(target, *args, n=1):
    ps = [mp.get_context("spawn").Process(target=target, args=args) for _ in range(n)]
    for p in ps: p.start()
    for p in ps: p.join(60)
    assert all(p.exitcode == 0 for p in ps)

def check(path):
    import sqlite3
    db = sqlite3.connect(path)
    q = lambda s: db.execute(s).fetchone()[0]
    assert q("SELECT COUNT(*) FROM offers") == RIDERS * 2          # every slot used, none twice
    assert q("SELECT COUNT(DISTINCT order_id) FROM offers") == RIDERS * 2
    assert q("SELECT COUNT(*) FROM users WHERE role='rider' AND load<>2") == 0

def test_parallel_dispatch_and_accept(tmp_path):
    path = str(tmp_path / "race.db")
    gate = mp.get_context("spawn").Barrier(WORKERS)
    run(setup, path)
    run(dispatcher, path, gate, n=WORKERS)
    check(path)
    run(accepter, path, gate, n=WORKERS)
    check(path)
    import sqlite3
    db = sqlite3.connect(path)
    assert db.execute("SELECT COUNT(*) FROM orders WHERE rider_id IS NOT NULL").fetchone()[0] == RIDERS * 2
