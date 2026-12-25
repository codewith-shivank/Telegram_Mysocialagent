"""Read-only checks. No polling, messages, payments, order creation or production writes."""

import asyncio
import logging
import os
import tempfile
from pathlib import Path

import httpx
from telegram import Bot

from evidence_store import Store
from instagram_monitor import InstagramMonitor
from mongo_db import database_name, get_client, tenant_database_name
from settings import load_settings


async def check():
    os.environ["PAYMENTS_MODE"] = "test"
    load_settings()
    logging.disable(logging.CRITICAL)
    ok = True
    for test in (False, True):
        name = "TELEGRAM_TEST_BOT_TOKEN" if test else "TELEGRAM_BOT_TOKEN"
        token = os.getenv(name)
        if not token:
            print(name, "absent")
            ok = False
            continue
        try:
            args = (
                {"base_url": lambda t: "https://api.telegram.org/bot" + t + "/test"} if test else {}
            )
            async with Bot(token, **args) as bot:
                print("Telegram test" if test else "Telegram", "getMe OK", bot.username)
        except Exception:
            print(name, "getMe failed")
            ok = False
    key = os.getenv("RAZORPAY_KEY_ID", "")
    secret = os.getenv("RAZORPAY_KEY_SECRET", "")
    if key.startswith("rzp_test_") and secret:
        try:
            async with httpx.AsyncClient(auth=(key, secret), trust_env=False, timeout=10) as c:
                r = await c.get("https://api.razorpay.com/v1/orders", params={"count": 1})
                print("Razorpay test read", r.status_code)
                ok &= r.status_code == 200
        except httpx.HTTPError:
            print("Razorpay test unavailable")
            ok = False
    else:
        print("Razorpay test pair unavailable")
        ok = False
    for k in (
        "RAZORPAY_WEBHOOK_SECRET",
        "IG_DM_TOKEN",
        "META_APP_SECRET",
        "META_VERIFY_TOKEN",
        "WHATSAPP_TOKEN",
        "WHATSAPP_PHONE_ID",
        "WHATSAPP_TEMPLATE",
    ):
        print(k, "present" if os.getenv(k) else "absent")
        ok &= bool(os.getenv(k))
    wa_token = os.getenv("WHATSAPP_TOKEN", "")
    wa_phone = os.getenv("WHATSAPP_PHONE_ID", "")
    version = os.getenv("INSTAGRAM_API_VERSION", "v24.0")
    if wa_token and wa_phone:
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=10) as c:
                r = await c.get(
                    f"https://graph.facebook.com/{version}/{wa_phone}",
                    params={"fields": "id,display_phone_number,verified_name"},
                    headers={"Authorization": "Bearer " + wa_token},
                )
                print("WhatsApp phone check", r.status_code)
                ok &= r.status_code == 200
        except httpx.HTTPError:
            print("WhatsApp phone check unavailable")
            ok = False
    with tempfile.TemporaryDirectory() as d:
        # Scratch tenant database, dropped afterwards: the check must not
        # write probe state into a real workspace.
        client = get_client()
        scratch = client[tenant_database_name(database_name(), "sandbox-providercheck")]
        store = Store(scratch, "main", Path(d) / "files")
        try:
            api = InstagramMonitor.from_env(store)
            result, _ = await api.check()
            print("Instagram", result, api.diagnostic)
            ok &= result == "OK"
        finally:
            client.drop_database(scratch.name)
            client.close()
    return int(not ok)


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(check()))
    except Exception:
        raise SystemExit("Check failed. Review local configuration.") from None
