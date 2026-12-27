"""Grounded support: facts come from the database through a tool."""
import logging, math, os, re, time
import httpx
from .core import one
from .dispatch import position

# a status word in any case; "will be delivered" is a forecast, not a claim
CLAIM = re.compile(r"(?<!\bbe )\b(placed|accepted|ready|picked[ _-]?up|delivered|cancell?ed)\b", re.I)

def invented_status(text, actual):
    found = {re.sub(r"[ _-]", "", w.lower()).replace("canceled", "cancelled") for w in CLAIM.findall(text)}
    return bool(found - {actual.replace("_", "").lower()})

def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a["lat"], a["lng"], b["lat"], b["lng"]))
    h = math.sin((la2-la1)/2)**2 + math.cos(la1)*math.cos(la2)*math.sin((lo2-lo1)/2)**2
    return 12742 * math.asin(math.sqrt(h))

def eta_seconds(o):
    if o["status"] in ("DELIVERED", "CANCELLED"):
        return None
    shop = dict(one("SELECT lat,lng FROM users WHERE id=?", o["restaurant_id"]))
    drop = {"lat": o["lat"], "lng": o["lng"]}
    rider = position(o["rider_id"]) if o["rider_id"] else None
    if o["status"] == "PICKED_UP":
        dist, wait = km(rider or shop, drop), 0
    else:
        dist = (km(rider, shop) if rider else 1.5) + km(shop, drop)
        wait = {"PLACED": 900, "ACCEPTED": 600}.get(o["status"], 60)
    return int(wait + dist / 18 * 3600)     # assumes 18 km/h in city traffic

def delay_reason(o):
    age = time.time() - o["updated"]
    s = o["status"]
    if s in ("DELIVERED", "CANCELLED"): return "NOT_APPLICABLE"
    if s == "PLACED" and not o["paid"]: return "PAYMENT_PENDING"
    if s == "PLACED" and age > 180: return "RESTAURANT_NOT_ACCEPTING"
    if s == "ACCEPTED" and age > 900: return "KITCHEN_DELAY"
    if s == "READY" and not o["rider_id"] and age > 60: return "NO_RIDER_AVAILABLE"
    if s == "READY" and o["rider_id"] and age > 600: return "PICKUP_DELAY"
    if s == "PICKED_UP" and age > 1800: return "TRANSIT_DELAY"
    return "ON_TIME"

def get_order(o):
    return {"order_id": o["id"], "status": o["status"], "paid": bool(o["paid"]),
            "rider_assigned": bool(o["rider_id"]), "eta_seconds": eta_seconds(o),
            "delay_reason": delay_reason(o)}

def template(f):
    eta = f" ETA about {max(1, f['eta_seconds'] // 60)} min." if f["eta_seconds"] else ""
    return f"Your order is {f['status']}.{eta} Delay check: {f['delay_reason']}."

async def answer(question, o):
    facts = get_order(o)
    reply = {"answer": template(facts), "source": "rules", **facts}
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        return reply
    model = os.getenv("LLM_MODEL", "gemini-3.8-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text":
            "You are food-delivery support. Use only the tool data. Give the status exactly once, "
            "do not mention any other order stage, and explain delay_reason in plain words."}]},
        "contents": [{"role": "user", "parts": [{"text": question}]}],
        "tools": [{"functionDeclarations": [{"name": "get_order",
                   "description": "Live facts for the customer's order"}]}],
        "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
        "generationConfig": {"thinkingConfig": {"thinkingLevel": "low"}},
    }
    try:
        async with httpx.AsyncClient(timeout=20, headers={"x-goog-api-key": key}) as c:
            async def call():
                res = await c.post(url, json=body)
                if res.status_code >= 400:
                    logging.warning("gemini %s: %s", res.status_code, res.text[:300])
                res.raise_for_status()
                return res.json()["candidates"][0]["content"]
            first = await call()
            use = next(p["functionCall"] for p in first["parts"] if "functionCall" in p)
            result = {"name": use["name"], "response": facts}
            if "id" in use:
                result["id"] = use["id"]
            body["contents"] += [first, {"role": "user", "parts": [{"functionResponse": result}]}]
            body["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
            last = await call()
        text = " ".join(p["text"] for p in last["parts"] if "text" in p and not p.get("thought"))
        if text and not invented_status(text, facts["status"]):
            reply.update(answer=text, source="llm")
        else:
            logging.warning("gemini answer rejected: %r", text)
    except Exception:
        logging.exception("gemini call failed, using rules")
    return reply
