"""Independent HTTPS web portal, provider callbacks and minimal readiness probe."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import traceback
from collections import OrderedDict
from html import escape
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route

from billing import Billing, verify
from member_panels import POLICIES
from membership import Denied, Ledger, enabled, now
from settings import load_settings


async def instagram(request, raw, l):
    account = os.getenv("IG_DM_ACCOUNT", "")
    secret = os.getenv("META_APP_SECRET", "")
    token = os.getenv("IG_DM_TOKEN", "")
    challenge = os.getenv("META_VERIFY_TOKEN", "")
    version = os.getenv("INSTAGRAM_API_VERSION", "v24.0")
    bot = os.getenv("TELEGRAM_USERNAME", "")
    if not (
        enabled("IG_DM_ENABLED")
        and enabled("PUBLIC_LAUNCH_APPROVED")
        and secret
        and challenge
        and token
        and re.fullmatch("[0-9]+", account)
        and re.fullmatch(r"v\d{1,2}\.0", version)
        and re.fullmatch("[A-Za-z0-9_]{5,32}", bot)
    ):
        return PlainTextResponse("Disabled", 404)
    if request.method == "GET":
        q = request.query_params
        if q.get("hub.mode") == "subscribe" and hmac.compare_digest(
            q.get("hub.verify_token", "").encode(), challenge.encode()
        ):
            return PlainTextResponse(q["hub.challenge"])
        raise Denied("Verification failed.")
    signature = request.headers.get("x-hub-signature-256", "")
    if not signature.startswith("sha256="):
        raise Denied("Invalid signature.")
    verify(secret, raw, signature[7:])
    data = json.loads(raw)
    if data["object"] != "instagram":
        raise Denied("Invalid object.")
    for entry in data["entry"]:
        if entry["id"] != account:
            continue
        for event in entry.get("messaging", []):
            message = event.get("message", {})
            if (
                message.get("is_echo")
                or message.get("text", "").strip().lower() != "monitor"
                or not 0 <= now() - event["timestamp"] / 1000 < 3600
                or event["recipient"]["id"] != account
            ):
                continue
            digest = hashlib.sha256(message["mid"].encode()).hexdigest()
            if not l.sql("INSERT OR IGNORE INTO dm_events VALUES(?,?)", (digest, now())).rowcount:
                continue
            try:
                async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
                    response = await client.post(
                        f"https://graph.instagram.com/{version}/{account}/messages",
                        headers={"Authorization": "Bearer " + token},
                        json={
                            "recipient": {"id": event["sender"]["id"]},
                            "message": {
                                "text": f"Open MySocialAgent for your private watchlist https://t.me/{bot}?start=dm"
                            },
                        },
                    )
                    response.raise_for_status()
            except httpx.HTTPError:
                l.sql("DELETE FROM dm_events WHERE digest=?", (digest,))
                raise
    l.sql("DELETE FROM dm_events WHERE at<?", (now() - 86400,))
    return PlainTextResponse("OK")


async def whatsapp_hook(request, raw, l):
    secret = os.getenv("META_APP_SECRET", "")
    challenge = os.getenv("META_VERIFY_TOKEN", "")
    if not (secret and challenge and os.getenv("WHATSAPP_TOKEN")):
        return PlainTextResponse("Disabled", 404)
    if request.method == "GET":
        q = request.query_params
        if q.get("hub.mode") == "subscribe" and hmac.compare_digest(
            q.get("hub.verify_token", "").encode(), challenge.encode()
        ):
            return PlainTextResponse(q["hub.challenge"])
        raise Denied("Verification failed.")
    signature = request.headers.get("x-hub-signature-256", "")
    if not signature.startswith("sha256="):
        raise Denied("Invalid signature.")
    verify(secret, raw, signature[7:])
    data = json.loads(raw)
    if data.get("object") != "whatsapp_business_account":
        raise Denied("Invalid object.")
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            for st in change.get("value", {}).get("statuses", []):
                wamid = str(st.get("id", ""))
                state = str(st.get("status", ""))
                if not wamid or state not in ("sent", "delivered", "read", "failed"):
                    continue
                digest = hashlib.sha256(f"{wamid}:{state}".encode()).hexdigest()
                if not l.sql("INSERT OR IGNORE INTO wa_events VALUES(?,?)", (digest, now())).rowcount:
                    continue
                mapped = "delivered" if state in ("delivered", "read") else ("failed" if state == "failed" else "accepted")
                l.sql(
                    "UPDATE delivery_log SET status=?, updated_at=? WHERE channel='wa' AND provider_ref=?",
                    (mapped, now(), wamid),
                )
    l.sql("DELETE FROM wa_events WHERE at<?", (now() - 86400,))
    return PlainTextResponse("OK")


def create_app(ledger=None):
    if ledger is None:
        load_settings()
        ledger = Ledger(
            Path(os.getenv("TELEGRAM_DATABASE_PATH", "private-data/telegram.db")).resolve().parent
        )
    l = ledger
    b = Billing(l)
    l.sql("CREATE TABLE IF NOT EXISTS dm_events(digest TEXT PRIMARY KEY,at INTEGER)")
    l.sql("CREATE TABLE IF NOT EXISTS wa_events(digest TEXT PRIMARY KEY,at INTEGER)")
    origin = os.getenv("PORTAL_ORIGIN", "")
    limits = OrderedDict()

    async def endpoint(request):
        path = request.url.path
        if path in ("/privacy", "/terms", "/refund"):
            return PlainTextResponse(POLICIES[path[1:]])
        if path == "/health":
            heartbeat = l.sql(
                "SELECT count(*) FROM health WHERE name IN ('dispatcher','scheduler') AND at>?",
                (now() - 240,),
            ).fetchone()[0]
            return PlainTextResponse(
                "ready" if heartbeat == 2 else "unavailable", 200 if heartbeat == 2 else 503
            )
        if path not in ("/hooks/razorpay", "/hooks/instagram", "/hooks/whatsapp", "/hooks/crypto"):
            if not (b.razor or b.crypto):
                return PlainTextResponse("Closed", 404)
            ip = request.client.host if request.client else "unknown"
            minute, count = limits.pop(ip, (0, 0))
            limits[ip] = (now() // 60, count + 1 if minute == now() // 60 else 1)
            if len(limits) > 4096:
                limits.popitem(last=False)
            if limits[ip][1] > 60:
                return PlainTextResponse("Retry later", 429)
            if (
                not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?", origin)
                or request.headers.get("host") != origin[8:]
            ):
                raise Denied("Unknown host.")
            if request.method == "POST" and (
                request.headers.get("origin") != origin
                or request.headers.get("content-type") != "application/json"
            ):
                raise Denied("Origin mismatch.")
            if path == "/":
                nonce = secrets.token_urlsafe(18)
                page = Path(__file__).with_name("portal.html").read_text(encoding="utf-8")
                policies = "\n\n".join(POLICIES.values())
                return HTMLResponse(
                    page.replace("NONCE", nonce)
                    .replace("POLICIES", escape(policies))
                    .replace("ENVIRONMENT", b.mode.upper()),
                    headers={
                        "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}' https://checkout.razorpay.com; frame-src https://*.razorpay.com; connect-src 'self' https://*.razorpay.com; style-src 'unsafe-inline'; img-src data: https://*.razorpay.com; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
                    },
                )
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 131072:
                return PlainTextResponse("Too large", 413)
            raw.extend(chunk)
        if path == "/hooks/razorpay":
            await b.webhook(bytes(raw), request.headers.get("x-razorpay-signature", ""))
            return PlainTextResponse("OK")
        if path == "/hooks/instagram":
            return await instagram(request, bytes(raw), l)
        if path == "/hooks/whatsapp":
            return await whatsapp_hook(request, bytes(raw), l)
        if path == "/hooks/crypto":
            if not b.crypto:
                return PlainTextResponse("Disabled", 404)
            b.crypto_webhook(bytes(raw), request.headers.get("x-crypto-signature", ""))
            return PlainTextResponse("OK")
        data = json.loads(raw)
        cookie = "__Host-msa"
        if path == "/login":
            uid = b.authenticate(data["code"], "code")
            response = JSONResponse({"ok": True})
            response.set_cookie(
                cookie,
                b.token(uid, "session"),
                secure=True,
                httponly=True,
                samesite="strict",
                max_age=1800,
            )
            return response
        uid = b.authenticate(request.cookies.get(cookie, ""), "session")
        if path == "/logout":
            l.sql("DELETE FROM web_login WHERE uid=?", (uid,))
            response = JSONResponse({"ok": True})
            response.delete_cookie(cookie, secure=True, httponly=True, samesite="strict")
            return response
        if path == "/account":
            plans = [
                dict(p)
                for p in l.sql(
                    "SELECT tier,targets,cases,mib,inr30,inr365 FROM plans ORDER BY rowid"
                )
            ]
            receipts = [
                dict(r)
                for r in l.sql(
                    "SELECT ref,tier,status,days,amount FROM orders WHERE uid=? AND currency='INR' ORDER BY rowid DESC LIMIT 12",
                    (uid,),
                )
            ]
            return JSONResponse(dict(tier=l.access(uid)["tier"], plans=plans, orders=receipts))
        if path == "/checkout":
            if data.get("agree") is not True:
                raise Denied("Please accept the terms.")
            return JSONResponse(await b.checkout(uid, data["tier"], int(data["days"])))
        if path == "/crypto/checkout":
            if data.get("agree") is not True:
                raise Denied("Please accept the terms.")
            return JSONResponse(b.crypto_checkout(uid, data["tier"], int(data["days"])))
        return JSONResponse({"status": await b.confirmation(uid, data)})

    async def handle(request):
        try:
            response = await endpoint(request)
        except Denied as exc:
            response = JSONResponse({"error": str(exc)}, 403)
        except (ValueError, KeyError, TypeError, AttributeError):
            response = JSONResponse({"error": "Invalid request"}, 400)
        except Exception as exc:
            l.event("portal_error")
            # Log only the exception type and source frames: exception text may embed secrets.
            print(
                "Portal error: " + type(exc).__name__,
                *traceback.format_list(traceback.extract_tb(exc.__traceback__)),
                file=sys.stderr,
                flush=True,
            )
            response = JSONResponse(
                {"error": "Service unavailable. Check receipts before retrying."}, 503
            )
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
            }
        )
        return response

    routes = [
        Route(path, handle, methods=["POST"])
        for path in (
            "/login",
            "/logout",
            "/account",
            "/checkout",
            "/crypto/checkout",
            "/confirmation",
            "/hooks/razorpay",
            "/hooks/crypto",
        )
    ]
    return Starlette(
        routes=routes
        + [
            Route("/", handle, methods=["GET", "HEAD"]),
            Route("/privacy", handle),
            Route("/terms", handle),
            Route("/refund", handle),
            Route("/health", handle),
            Route("/hooks/instagram", handle, methods=["GET", "POST"]),
            Route("/hooks/whatsapp", handle, methods=["GET", "POST"]),
        ]
    )
