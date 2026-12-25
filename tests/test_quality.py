"""Targeted regressions for cleanup, bug fixes, feature gates, and UX feedback."""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from northstar_panels import _truncate_html
from telegram.constants import ChatAction

from evidence_store import Store
from membership import Ledger, now
from portal import create_app
from providers import SimulatedProvider
from telegram_evidence import Interface
from tenants import TenantManager
from watches import add_watch, parse_target
from workers import scan

ROOT = Path(__file__).resolve().parent.parent


class HtmlTruncation(unittest.TestCase):
    def test_does_not_split_tag_or_entity_and_closes_open_tags(self):
        long = "<b>hello</b> " + ("<i>alpha &amp; beta</i> " * 100)
        out = _truncate_html(long, 120)
        self.assertTrue(out.endswith("…"))
        self.assertNotIn("<i", out.replace("<i>", "").replace("</i>", ""))
        self.assertLessEqual(len(out), 120)
        self.assertEqual(out.count("<i>"), out.count("</i>"))
        self.assertFalse(re.search(r"<[^>]*$", out[:-1]))
        self.assertFalse(re.search(r"&[^;]*$", out[:-1]))
        self.assertEqual(_truncate_html("short", 120), "short")


class TypingFeedback(unittest.IsolatedAsyncioTestCase):
    async def test_router_typing_is_best_effort(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            interface = Interface(Store(root / "telegram.db", root / "evidence"), 42, None)
            self.addCleanup(interface.store.conn.close)
            ctx = NS(bot=AsyncMock())
            await interface.typing(ctx, 99)
            ctx.bot.send_chat_action.assert_awaited_once_with(
                chat_id=99, action=ChatAction.TYPING
            )
            ctx.bot.send_chat_action.side_effect = RuntimeError("network down")
            await interface.typing(ctx, 99)  # must never raise

    def test_portal_has_loading_feedback_and_valid_script(self):
        html = (ROOT / "portal.html").read_text(encoding="utf-8")
        self.assertIn('id="loading"', html)
        self.assertIn('aria-live="polite"', html)
        self.assertIn("prefers-reduced-motion", html)
        self.assertIn("spinner", html)
        script = re.search(r"<script[^>]*>(.*?)</script>", html, re.S).group(1)
        with tempfile.NamedTemporaryFile("w", suffix=".js") as f:
            f.write(script)
            f.flush()
            result = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class FeatureGateRegressions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.l = Ledger(Path(self.d.name) / "sandbox")
        self.addCleanup(self.l.db.close)
        self.l.register(43)
        self.l.register(44)

    async def test_crypto_expire_closes_stale_pending_invoices(self):
        with patch.dict("os.environ", {"PAYMENTS_MODE": "test", "CRYPTO_ENABLED": "true", "CRYPTO_WEBHOOK_SECRET": "s"}, clear=True):
            from billing import Billing
            b = Billing(self.l)
            self.assertTrue(b.crypto)
            ref = b.crypto_checkout(43, "Pro", 30)["ref"]
            self.assertEqual(b.order(ref)["status"], "pending")
            # A fresh invoice stays pending; a stale one expires without a webhook.
            b.crypto_expire()
            self.assertEqual(b.order(ref)["status"], "pending")
            self.l.sql(
                "UPDATE crypto_invoices SET expires_at=? WHERE ref=?", (now() - 1, ref)
            )
            b.crypto_expire()
            self.assertEqual(b.order(ref)["status"], "expired")

    async def test_scan_skips_blocked_linked_instagram_accounts(self):
        self.l.sql("UPDATE members SET blocked=1 WHERE uid=44")
        env = {"IG_ACCOUNT_43": "111", "IG_TOKEN_43": "tok", "IG_ACCOUNT_44": "222",
               "IG_TOKEN_44": "tok", "TESTER_IDS": "43,44"}
        monitor = NS(check=AsyncMock(return_value=("OK", [("u", 1, 1, 1, ""), []])))
        with patch.dict("os.environ", env, clear=True), patch("workers.linked", return_value=monitor):
            await scan(self.l, 42)
        self.assertEqual(self.l.sql("SELECT checks FROM members WHERE uid=43").fetchone()[0], 1)
        self.assertEqual(self.l.sql("SELECT checks FROM members WHERE uid=44").fetchone()[0], 0)

    async def test_scan_isolates_broken_owner_and_member_workspaces(self):
        # A corrupt owner DB must not abort member scans or the scheduler
        # heartbeat; failures are recorded per workspace instead.
        root = Path(self.d.name)
        broken_owner = root / "broken-owner" / "telegram.db"
        broken_owner.parent.mkdir(parents=True)
        broken_owner.write_bytes(b"not a sqlite database")
        # Member 44 has a corrupt workspace DB; member 43 has a due watch.
        broken_member = self.l.folder / "users" / "44" / "telegram.db"
        broken_member.parent.mkdir(parents=True)
        broken_member.write_bytes(b"not a sqlite database")
        self.l.apply_reference_quota_profile()
        store43 = Store(
            self.l.folder / "users" / "43" / "telegram.db",
            self.l.folder / "users" / "43" / "evidence",
        )
        self.addCleanup(store43.conn.close)
        add_watch(store43.conn, parse_target("https://example.com/page"), 900, now_ts=1000)
        with patch.dict("os.environ", {"TESTER_IDS": "43,44"}, clear=True):
            await scan(
                self.l,
                42,
                simulator=SimulatedProvider(),
                now_fn=lambda: 2000,
                owner_db=broken_owner,
                owner_evidence=root / "broken-owner" / "evidence",
            )
        # Member 43's due watch was checked despite both broken workspaces...
        self.assertEqual(self.l.sql("SELECT checks FROM members WHERE uid=43").fetchone()[0], 1)
        # ...the scheduler heartbeat was still refreshed...
        self.assertIsNotNone(
            self.l.sql("SELECT at FROM health WHERE name='scheduler'").fetchone()
        )
        # ...and each failure was recorded per workspace, not fatal.
        failures = self.l.sql(
            "SELECT count(*) FROM events WHERE category='scan_failed'"
        ).fetchone()[0]
        self.assertEqual(failures, 2)

    async def test_tenant_poller_release_allows_reacquire(self):
        with patch.dict("os.environ", {"PAYMENTS_MODE": "test", "SIMULATOR_ENABLED": "true"}, clear=True):
            tm = TenantManager(self.l, Path(self.d.name))
            self.l.grant(43, "Premium", 30, "premium43")
            token = "123456:ABCdef" + "x" * 30
            tm.provision("t1", 43, "Brand", "Premium", token, "brand_bot", 43)
            self.assertTrue(tm.acquire_poller("t1"))
            with self.assertRaises(Exception):
                tm.acquire_poller("t1")
            tm.release_poller("t1")
            self.assertTrue(tm.acquire_poller("t1"))

    async def test_portal_health_and_policy_pages(self):
        with patch.dict("os.environ", {"PAYMENTS_MODE": "off"}, clear=True):
            app = create_app(self.l)
            from httpx import ASGITransport, AsyncClient
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="https://example.org"
            ) as client:
                self.assertEqual((await client.get("/privacy")).status_code, 200)
                self.assertEqual((await client.get("/health")).status_code, 503)
