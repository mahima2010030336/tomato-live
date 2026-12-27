"""Usage: python simulate.py http://localhost:8000   (server needs EVAL_HOOKS=1)"""
import asyncio, hashlib, hmac, json, os, random, sys, time, uuid
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
SECRET = os.getenv("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
H = lambda a: {"Authorization": f"Bearer {a['token']}"}
LAT, LNG = 17.45, 78.35

async def rider_loop(c, rider, stop):
    while not stop.is_set():
        await c.post(f"/api/riders/{rider['id']}/location", headers=H(rider),
                     json={"lat": LAT + random.uniform(-.008, .008), "lng": LNG + random.uniform(-.008, .008)})
        res = await c.get(f"/api/riders/{rider['id']}/offers", headers=H(rider))
        for o in res.json()["offers"]:
            ok = await c.post(f"/api/riders/{rider['id']}/offers/{o['offer_id']}/accept", headers=H(rider))
            if ok.status_code == 200:
                for s in ("PICKED_UP", "DELIVERED"):
                    await asyncio.sleep(2)
                    await c.post(f"/api/orders/{o['order_id']}/status", json={"status": s}, headers=H(rider))
        await asyncio.sleep(5)

async def one_order(c, a):
    shop, cust = random.choice(a["restaurants"]), random.choice(a["customers"])
    o = (await c.post("/api/orders", json={"restaurant_id": shop["id"], "total": 250},
                      headers={**H(cust), "Idempotency-Key": uuid.uuid4().hex})).json()
    raw = json.dumps({"id": uuid.uuid4().hex, "type": "payment.succeeded",
                      "data": {"order_id": o["id"], "amount": 250}})
    t = int(time.time())
    sig = hmac.new(SECRET.encode(), f"{t}.{raw}".encode(), hashlib.sha256).hexdigest()
    await c.post("/api/payments/webhook", content=raw, headers={"X-Signature": f"t={t},v1={sig}"})
    for s in ("ACCEPTED", "READY"):
        await c.post(f"/api/orders/{o['id']}/status", json={"status": s}, headers=H(shop))
    return o["id"], cust

async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as c:
        a = (await c.post("/api/eval/actors", json={"riders": 100, "restaurants": 10, "customers": 50,
                          "near": {"lat": LAT, "lng": LNG}, "rider_capacity": 2})).json()
        stop = asyncio.Event()
        riders = [asyncio.create_task(rider_loop(c, x, stop)) for x in a["riders"]]
        orders = [await one_order(c, a) for _ in range(200)]
        for _ in range(60):
            states = [(await c.get(f"/api/orders/{i}", headers=H(u))).json()["status"] for i, u in orders]
            print(f"delivered {states.count('DELIVERED')}/200")
            if states.count("DELIVERED") == 200: break
            await asyncio.sleep(5)
        stop.set()
        await asyncio.gather(*riders)

asyncio.run(main())
