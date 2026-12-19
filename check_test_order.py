"""Opt-in sandbox smoke test. One unpaid Razorpay order, no capture or checkout."""

import asyncio
import logging
import os
import secrets
import tempfile
from pathlib import Path

from billing import Billing
from membership import Ledger
from settings import load_settings


async def check():
    logging.disable(logging.CRITICAL)
    os.environ.update(PAYMENTS_MODE="test", RAZORPAY_ENABLED="true")
    load_settings()
    if not os.getenv("RAZORPAY_KEY_ID", "").startswith("rzp_test_"):
        raise ValueError("Only test credentials are permitted")
    if not os.getenv("RAZORPAY_WEBHOOK_SECRET"):
        # This CLI never exposes a webhook. Do not persist or reuse this secret.
        os.environ["RAZORPAY_WEBHOOK_SECRET"] = secrets.token_hex(32)
    with tempfile.TemporaryDirectory() as d:
        l = Ledger(Path(d) / "sandbox")
        try:
            b = Billing(l)
            l.register(1)
            order = await b.checkout(1, "Pro", 30)
            print("Test order creation accepted.")
            fetched = await b.api("orders/" + order["order_id"])
            if not (
                fetched["id"] == order["order_id"]
                and fetched["amount"] == order["amount"] == 19900
                and fetched["currency"] == "INR"
                and fetched["receipt"] == order["ref"]
                and fetched["status"] == "created"
                and fetched["amount_paid"] == 0
                and l.access(1)["tier"] == "Basic"
            ):
                raise ValueError("Order reconciliation failed")
            print("Verified Pro order, INR 199, unpaid, no access granted.")
        finally:
            l.db.close()


if __name__ == "__main__":
    try:
        asyncio.run(check())
    except Exception as error:
        response = getattr(error, "response", None)
        print(
            "Sandbox check incomplete", type(error).__name__, getattr(response, "status_code", "")
        )
        raise SystemExit(1) from None
