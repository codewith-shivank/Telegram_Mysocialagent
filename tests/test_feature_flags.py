"""Feature flag safety: keep release gates off by default, verify disabled paths in isolated sandboxes."""

import hashlib
import hmac
import json
import os
import tempfile
import unittest
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx

from billing import Billing
from tests.mongo_fixture import drop_database, fresh_database
from evidence_store import Store
from instagram_monitor import InstagramMonitor
from membership import Ledger, now
from portal import create_app
from providers import SimulatedProvider, run_provider_check
from telegram_evidence import Interface, PublicRouter
from workers import deliver

EXAMPLE = Path(__file__).resolve().parent.parent / ".env.telegram.example"


class FeatureFlags(unittest.IsolatedAsyncioTestCase):
    def test_release_gates_stay_disabled_in_template(self):
        values = {}
        for line in EXAMPLE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
        for key in (
            "PUBLIC_LAUNCH_APPROVED",
            "STARS_ENABLED",
            "RAZORPAY_ENABLED",
            "LIVE_PAYMENTS_APPROVED",
            "PAYMENT_TESTS_APPROVED",
            "IG_DM_ENABLED",
            "INSTAGRAM_MONITOR_ENABLED",
            "CRYPTO_ENABLED",
            "SIMULATOR_ENABLED",
            "TRIAL_ENABLED",
        ):
            self.assertEqual(values.get(key), "false", key)
        self.assertEqual(values.get("PAYMENTS_MODE"), "off")

    async def test_payment_and_monitoring_flags_run_in_sandbox_without_errors(self):
        env = {
            "PAYMENTS_MODE": "test",
            "PUBLIC_LAUNCH_APPROVED": "false",
            "STARS_ENABLED": "true",
            "RAZORPAY_ENABLED": "true",
            "RAZORPAY_KEY_ID": "rzp_test_fixture",
            "RAZORPAY_KEY_SECRET": "secret",
            "RAZORPAY_WEBHOOK_SECRET": "hook",
            "CRYPTO_ENABLED": "true",
            "CRYPTO_WEBHOOK_SECRET": "cryptohook",
            "PORTAL_ORIGIN": "https://example.org",
            "SIMULATOR_ENABLED": "true",
            "TRIAL_ENABLED": "true",
            "TRIAL_DAYS": "5",
            "TRIAL_WATCHES": "15",
            "INSTAGRAM_MONITOR_ENABLED": "true",
            "INSTAGRAM_ACCESS_TOKEN": "fixture",
            "INSTAGRAM_API_VERSION": "v24.0",
            "INSTAGRAM_MONITOR_INTERVAL_SECONDS": "3600",
            "WHATSAPP_TOKEN": "watok",
            "WHATSAPP_PHONE_ID": "123456",
            "WHATSAPP_TEMPLATE": "tpl",
            "WHATSAPP_TO_43": "919876543210",
            "META_APP_SECRET": "metasecret",
            "META_VERIFY_TOKEN": "verify",
            "TESTER_IDS": "43",
        }
        with patch.dict(os.environ, env, clear=True):
            d = tempfile.TemporaryDirectory()
            self.addCleanup(d.cleanup)
            root = Path(d.name) / "sandbox"
            mongo_client, mongo_db = fresh_database()
            self.addCleanup(drop_database, mongo_client, mongo_db)
            l = Ledger(mongo_db)
            l.register(43)
            b = Billing(l)
            store = Store(mongo_db, "main", root / "evidence")
            router = PublicRouter(Interface(store, 42, UTC), root / "users", UTC)
            self.addCleanup(router.close)
            service = router.connect(l)
            service.billing = b

            ctx = NS(bot=AsyncMock(), user_data={})
            shown = AsyncMock()

            # Stars offers, webcode, and invoice creation.
            self.assertTrue(await b.panel(43, "offers", ctx, shown))
            self.assertTrue(await b.panel(43, "webcode", ctx, shown))
            self.assertTrue(await b.panel(43, "buy:Pro:30", ctx, shown))
            ctx.bot.send_invoice.assert_awaited_once()

            # Sandbox crypto invoice + signed webhook.
            invoice = b.crypto_checkout(43, "Pro", 30)
            body = json.dumps({
                "event": "invoice.paid", "ref": invoice["ref"], "uid": 43,
                "amount": invoice["amount"], "currency": "USDC", "tx_hash": "0x" + "a" * 32,
            }).encode()
            sig = hmac.new(b"cryptohook", body, hashlib.sha256).hexdigest()
            self.assertEqual(b.crypto_webhook(body, sig), "paid")

            # Web portal checkout + hooks in sandbox mode (no external HTTP).
            app = create_app(l)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://example.org"
            ) as client:
                page = await client.get("/", headers={"Host": "example.org"})
                self.assertEqual(page.status_code, 200)
                self.assertIn("TEST", page.text)
                self.assertEqual((await client.get("/health")).status_code, 503)
                crypto_body = json.dumps({"event": "invoice.refunded", "ref": invoice["ref"],
                                          "amount": invoice["amount"], "currency": "USDC",
                                          "tx_hash": "0x" + "a" * 32}).encode()
                hook = await client.post(
                    "/hooks/crypto", content=crypto_body,
                    headers={"X-Crypto-Signature": hmac.new(b"cryptohook", crypto_body, hashlib.sha256).hexdigest()},
                )
                self.assertEqual(hook.status_code, 200)

            # Linked Instagram monitor with a mocked Graph API response.
            async def graph(self, request):
                return httpx.Response(200, json={
                    "id": "12345", "username": "linked_user", "followers_count": 10,
                    "follows_count": 5, "media_count": 3, "biography": "hi",
                })

            with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", graph):
                monitor = InstagramMonitor(
                    store, "fixture", True, 900, "v24.0", facebook_ig_id="12345"
                )
                result, payload = await monitor.check()
            self.assertEqual(result, "OK")
            self.assertEqual(payload[0][0], "linked_user")

            # Simulated provider path used by sandbox watch checks.
            outcome, _ = await run_provider_check(
                {"id": 1, "platform": "web", "target_type": "page", "canonical_key": "web:page:demo"},
                simulator=SimulatedProvider(),
            )
            self.assertEqual(outcome.state, "ACTIVE")

            # WhatsApp delivery path with a mocked sink.
            l.grant(43, "Premium", 30, "premium43")
            l.update_member(43, wa=1, wa_verified=1, wa_number="919876543210")
            l.enqueue(43, "Sandbox alert", "wa", tag="wa:flag:1")
            await deliver(l, AsyncMock(), 42, wa_sink=AsyncMock(return_value="wamid.1"))
            self.assertEqual(l.delivery_c.find_one({"provider_ref": "wamid.1"})["status"],
                             "accepted")

    async def test_public_launch_dm_webhook_dry_run(self):
        env = {
            "PAYMENTS_MODE": "off",
            "PUBLIC_LAUNCH_APPROVED": "true",
            "IG_DM_ENABLED": "true",
            "IG_DM_ACCOUNT": "123",
            "IG_DM_TOKEN": "fixture",
            "META_APP_SECRET": "metasecret",
            "META_VERIFY_TOKEN": "verify",
            "TELEGRAM_USERNAME": "ExampleBot",
            "INSTAGRAM_API_VERSION": "v24.0",
            "WHATSAPP_TOKEN": "watok",
            "WHATSAPP_PHONE_ID": "123456",
            "WHATSAPP_TEMPLATE": "tpl",
        }
        with patch.dict(os.environ, env, clear=True):
            d = tempfile.TemporaryDirectory()
            self.addCleanup(d.cleanup)
            mongo_client, mongo_db = fresh_database()
            self.addCleanup(drop_database, mongo_client, mongo_db)
            l = Ledger(mongo_db)
            app = create_app(l)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://example.org"
            ) as client:
                verify = await client.get(
                    "/hooks/instagram",
                    params={"hub.mode": "subscribe", "hub.verify_token": "verify", "hub.challenge": "abc"},
                )
                self.assertEqual(verify.text, "abc")
                raw = json.dumps({"object": "instagram", "entry": [{
                    "id": "123",
                    "messaging": [{
                        "message": {"text": "MONITOR", "mid": "m1"},
                        "sender": {"id": "456"}, "recipient": {"id": "123"},
                        "timestamp": now() * 1000,
                    }],
                }]}).encode()
                sig = "sha256=" + hmac.new(b"metasecret", raw, hashlib.sha256).hexdigest()
                with patch.object(
                    httpx.AsyncHTTPTransport, "handle_async_request",
                    return_value=httpx.Response(200, json={"message_id": "x"}),
                ):
                    response = await client.post(
                        "/hooks/instagram", content=raw, headers={"X-Hub-Signature-256": sig}
                    )
                self.assertEqual(response.status_code, 200)
