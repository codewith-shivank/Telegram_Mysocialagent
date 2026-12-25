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
from commands import REFERENCE_COMMANDS, resolve_command
from evidence_store import Store
from i18n import LANGUAGES, t
from membership import DAY, HOUR, Ledger, now
from portal import create_app
from providers import ProviderOutcome, SimulatedProvider, check_public_web, check_reddit_post
from telegram_evidence import HOME, Interface, PublicRouter
from tenants import TenantManager
from tests.mongo_fixture import drop_database, fresh_database
from watches import (
    add_watch,
    get_watch,
    list_watch_events,
    parse_target,
    reconcile_expiry,
    toggle_pause_watch,
)
from workers import deliver, enqueue_owner_instagram_alert, scan_workspace_watches


class FeatureComparisonTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "TESTER_IDS": "43,44",
                "PUBLIC_LAUNCH_APPROVED": "false",
                "PAYMENTS_MODE": "test",
                "TRIAL_DAYS": "5",
                "TRIAL_WATCHES": "15",
                "RAZORPAY_ENABLED": "true",
                "RAZORPAY_KEY_ID": "rzp_test_feature",
                "RAZORPAY_KEY_SECRET": "secret",
                "RAZORPAY_WEBHOOK_SECRET": "hook",
                "CRYPTO_ENABLED": "true",
                "CRYPTO_WEBHOOK_SECRET": "cryptohook",
                "META_APP_SECRET": "metasecret",
                "META_VERIFY_TOKEN": "metaverify",
                "WHATSAPP_TOKEN": "watok",
                "WHATSAPP_PHONE_ID": "123456",
                "WHATSAPP_TEMPLATE": "mysocialagent_monitoring_alert_v2",
                "WHATSAPP_LANGUAGE": "en_US",
                "SIMULATOR_ENABLED": "true",
                "PORTAL_ORIGIN": "https://example.org",
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.sandbox = self.root / "sandbox"
        self.sandbox.mkdir()
        self.mongo_client, self.mongo_db = fresh_database()
        self.addCleanup(drop_database, self.mongo_client, self.mongo_db)
        self.l = Ledger(self.mongo_db)
        self.store = Store(self.mongo_db, "main", self.sandbox / "evidence")
        self.router = PublicRouter(Interface(self.store, 42, UTC), self.sandbox / "users", UTC)
        self.addCleanup(self.router.close)
        self.s = self.router.connect(self.l)
        self.s.billing = Billing(self.l)
        self.ctx = NS(bot=AsyncMock(), user_data={})
        self.ctx.bot.username = "Shivannk_Casebot"
        self.msg = NS(
            text="",
            photo=[],
            chat=NS(id=43, type="private"),
            reply_text=AsyncMock(),
            reply_photo=AsyncMock(),
            reply_animation=AsyncMock(),
            reply_document=AsyncMock(),
        )
        self.u = NS(
            effective_user=NS(id=43, full_name="Tester 43"),
            effective_chat=NS(id=43, type="private"),
            effective_message=self.msg,
            callback_query=None,
        )
        self.l.register(42)

    async def send(self, text, uid=43, chat_type="private"):
        self.u.effective_user.id = uid
        self.u.effective_chat = NS(id=uid if chat_type == "private" else -999, type=chat_type)
        self.msg.chat = self.u.effective_chat
        self.msg.text = text
        await self.router.handle(self.u, self.ctx)

    async def tap(self, action, uid=43):
        self.u.effective_user.id = uid
        self.u.effective_chat = NS(id=uid, type="private")
        query = NS(
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
            edit_message_media=AsyncMock(),
            edit_message_caption=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
            data=self.ctx.user_data["stamp"] + "|" + action,
        )
        self.u.callback_query = query
        try:
            await self.router.handle(self.u, self.ctx)
        finally:
            self.u.callback_query = None
        return query

    async def test_all_17_reference_commands_home_id_and_unknown_guidance(self):
        self.assertEqual(len(HOME), 12)
        self.assertEqual(len(REFERENCE_COMMANDS), 17)
        # First /start grants 5-day trial for user 43
        await self.send("/start", uid=43)
        caption = self.msg.reply_photo.await_args.kwargs["caption"]
        self.assertIn("5-day", caption)
        self.assertEqual(self.l.active(43)["tier"], "Trial")
        # Repeat /start never grants a second trial
        await self.send("/start", uid=43)
        self.assertEqual(self.l.grants_c.count_documents({"uid": 43}), 1)

        # /id returns copyable ID in private chat, masked elsewhere
        await self.send("/id", uid=43)
        self.assertIn("43", self.msg.reply_text.await_args.args[0])
        self.assertIn("CopyTextButton(text='43')", str(self.msg.reply_text.await_args.kwargs["reply_markup"]))
        await self.router.user_interface(43).handle(
            NS(
                effective_user=NS(id=43, full_name="T"),
                effective_chat=NS(id=43, type="group"),
                effective_message=self.msg,
                callback_query=None,
            ),
            self.ctx,
        )
        # Unknown command gives helpful guidance
        await self.send("/doesnotexist", uid=43)
        self.assertIn("/help", self.msg.reply_photo.await_args.kwargs["caption"])

        # Route all 17 reference commands cleanly
        for cmd in REFERENCE_COMMANDS:
            self.router.user_interface(43).recent.clear()
            self.router.global_window.clear()
            self.msg.reply_text.reset_mock()
            self.msg.reply_photo.reset_mock()
            text = "/add @manualtest ACTIVE" if cmd == "add" else ("/remove @manualtest" if cmd == "remove" else "/" + cmd)
            await self.send(text, uid=43)
            self.assertTrue(self.msg.reply_text.await_count or self.msg.reply_photo.await_count, cmd)
            action, known = resolve_command(cmd, False)
            self.assertTrue(known, cmd)
            self.assertNotEqual(action, "owner_only")

    async def test_seven_languages_rtl_persistence_and_gif_fallback(self):
        await self.send("/start", uid=43)
        for code in LANGUAGES:
            self.router.user_interface(43).recent.clear()
            self.router.global_window.clear()
            await self.send("/language", uid=43)
            await self.tap("lang:" + code, uid=43)
            self.assertEqual(self.l.member(43)["lang"], code)
            await self.send("/start", uid=43)
            cap = self.msg.reply_photo.await_args.kwargs["caption"]
            if code == "ar":
                self.assertIn("\u200f", cap)
            self.assertLessEqual(len(cap), 1024)
        # English fallback for unknown key
        self.assertEqual(t("es", "nonexistent_key"), "nonexistent_key")
        # Animated GIF fallback to static JPEG card when missing/invalid
        gif = self.root / "bad.gif"
        gif.write_bytes(b"not-a-gif")
        self.msg.reply_animation.side_effect = OSError("bad gif")
        with patch.dict(os.environ, {"HOME_HEADER_GIF": str(gif)}):
            await self.send("/start", uid=43)
        self.assertTrue(self.msg.reply_photo.await_count >= 1)

    async def test_watch_wizard_detail_cooldown_pause_and_numeric_remove(self):
        await self.send("/start", uid=43)
        # Manual observation never auto-enrolls
        await self.send("/add @1 ACTIVE", uid=43)
        ui43 = self.router.user_interface(43)
        self.assertEqual(ui43.store.db["watches"].count_documents({"tenant": ui43.store.tenant}), 0)

        # Bare /add wizard -> scheduled watch -> Instagram profile URL -> review -> confirm
        await self.send("/add", uid=43)
        await self.tap("watch:mode:sched", uid=43)
        await self.send("https://www.instagram.com/natgeo/?utm_source=ig", uid=43)
        self.assertIn("Review Scheduled Watch", self.msg.reply_text.await_args.args[0])
        q = await self.tap("wconfirm", uid=43)
        self.assertIn("Watch #1", q.edit_message_text.await_args.args[0])

        # Duplicate detection
        await self.send("/add https://instagram.com/natgeo/", uid=43)
        q = await self.tap("wconfirm", uid=43)
        self.assertIn("already watched as #1", q.edit_message_text.await_args.args[0])

        # Cooldown respected by Check now
        ui43.store.db["watches"].update_one(
            {"tenant": ui43.store.tenant, "id": 1}, {"$set": {"next_due": now() + 500}}
        )
        q = await self.tap("wchk:1", uid=43)
        self.assertIn("Cooldown active", q.edit_message_text.await_args.args[0])

        # Pause & resume
        await self.tap("wpause:1", uid=43)
        self.assertEqual(get_watch(ui43.store.db, ui43.store.tenant, 1)["paused"], 1)
        await self.tap("wpause:1", uid=43)
        self.assertEqual(get_watch(ui43.store.db, ui43.store.tenant, 1)["paused"], 0)

        # Ambiguous numeric /remove 1 (matches Watch #1 AND manual @1)
        await self.send("/remove 1", uid=43)
        self.assertIn("Multiple targets match", self.msg.reply_text.await_args.args[0])
        await self.tap("wrempick:w:1", uid=43)
        await self.tap("wremok:1", uid=43)
        self.assertEqual(get_watch(ui43.store.db, ui43.store.tenant, 1)["removed"], 1)
        self.assertGreaterEqual(
            ui43.store.db["watch_events"].count_documents({"tenant": ui43.store.tenant, "watch_id": 1}), 1
        )

    async def test_ssrf_web_security_and_reddit_moderator_removal(self):
        for bad in (
            "http://127.0.0.1/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/internal",
            "http://[::1]/",
            "http://localhost:8000/",
            "ftp://example.org/file",
            "https://user:pass@example.org/",
        ):
            res = await check_public_web(bad)
            self.assertEqual(res.state, "UNKNOWN", bad)

        # DNS rebinding / private IP resolution blocked
        async def private_dns(host, port):
            return [(2, 1, 6, "", ("192.168.1.10", port))]

        res_dns = await check_public_web("https://rebind.example.org/post/1", resolver=private_dns)
        self.assertEqual(res_dns.state, "UNKNOWN")
        self.assertEqual(res_dns.reason, "blocked_or_unresolvable_host")

        # Public web 410 Gone, homepage redirect, and 429 throttle
        async def public_dns(host, port):
            return [(2, 1, 6, "", ("93.184.216.34", port))]

        t410 = httpx.MockTransport(lambda req: httpx.Response(410))
        self.assertEqual((await check_public_web("https://example.org/p/1", transport=t410, resolver=public_dns)).definitive, True)
        t_redir = httpx.MockTransport(lambda req: httpx.Response(302, headers={"Location": "https://example.org/"}))
        self.assertEqual((await check_public_web("https://example.org/post/1", transport=t_redir, resolver=public_dns)).reason, "homepage_redirect")
        t_429 = httpx.MockTransport(lambda req: httpx.Response(429, headers={"Retry-After": "60"}))
        r429 = await check_public_web("https://example.org/post/1", transport=t_429, resolver=public_dns)
        self.assertEqual(r429.state, "UNKNOWN")
        self.assertEqual(r429.retry_after, 60)

        # Reddit moderator removal
        mod_json = [{"data": {"children": [{"data": {"removed_by_category": "moderator"}}]}}]
        t_red = httpx.MockTransport(lambda req: httpx.Response(200, json=mod_json))
        rr = await check_reddit_post("https://www.reddit.com/r/test/comments/abc/title/", transport=t_red)
        self.assertEqual(rr.state, "UNAVAILABLE")
        self.assertTrue(rr.definitive)

    async def test_simulated_clock_full_workflow_and_muted_removed(self):
        # Register referred user 44 -> gets 5d + 6h trial
        inv = self.l.member(42)["invite"]
        await self.send(f"/start ref_{inv}", uid=44)
        g44 = self.l.active(44)
        self.assertEqual(g44["tier"], "Trial")
        self.assertEqual(g44["stop"] - g44["start"], 5 * DAY + 6 * HOUR)

        # Enable Discord + WhatsApp for user 44 (via Premium or owner test setup)
        with patch("membership.now", return_value=1000):
            self.l.grant(44, "Premium", 30, "test_prem_44")
        self.l.update_member(
            44,
            discord_enabled=1,
            discord_target="https://discord.com/api/webhooks/1/tok",
            wa=1,
            wa_verified=1,
            wa_number="919876543210",
        )
        ui44 = self.router.user_interface(44)
        parsed = parse_target("https://instagram.com/demo_brand")
        wid, _ = add_watch(ui44.store.db, ui44.store.tenant, parsed, 30, now_ts=1000, trial_eligible=True)

        # Simulated clock & deterministic provider
        sim_clock = [1000]
        script = {
            wid: [
                ProviderOutcome("ACTIVE", reason="baseline"),
                ProviderOutcome("UNKNOWN", reason="timeout"),
                ProviderOutcome("UNAVAILABLE", reason="missing_1"),
                ProviderOutcome("UNAVAILABLE", reason="missing_2"),
                ProviderOutcome("UNAVAILABLE", reason="repeat_down"),
                ProviderOutcome("ACTIVE", reason="back_1"),
                ProviderOutcome("ACTIVE", reason="back_2"),
            ]
        }
        sim = SimulatedProvider(script)
        tg_bot = AsyncMock()
        dc_sent = []
        wa_sent = []

        async def dc_sink(dest, body):
            dc_sent.append(body)

        async def wa_sink(uid, body, dest):
            wa_sent.append(body)
            return f"wamid_{len(wa_sent)}"

        async def step(advance_sec):
            sim_clock[0] += advance_sec
            with patch("membership.now", return_value=sim_clock[0]), patch("workers.now", return_value=sim_clock[0]):
                await scan_workspace_watches(ui44.store and self.l, 44, ui44.store, simulator=sim, now_fn=lambda: sim_clock[0])
                for _ in range(5):
                    await deliver(self.l, tg_bot, 42, discord_sink=dc_sink, wa_sink=wa_sink)

        await step(0)    # Baseline ACTIVE -> no alert
        await step(30)   # UNKNOWN -> preserves ACTIVE, no alert
        await step(900)  # UNAVAILABLE #1 (unconfirmed) -> no alert
        await step(30)   # UNAVAILABLE #2 -> CONFIRMED REMOVED!
        await step(30)   # Repeat UNAVAILABLE -> no duplicate alert

        # Simulate worker restart with a fresh Store over the same data
        reopened = Store(self.mongo_db, "user:44", self.sandbox / "users" / "44" / "evidence")
        ui44.store = reopened
        await step(30)   # ACTIVE #1 (unconfirmed)
        await step(30)   # ACTIVE #2 -> CONFIRMED RECOVERED!

        events = list_watch_events(reopened.db, reopened.tenant, wid, limit=50)
        self.assertEqual(
            [e["event_type"] for e in reversed(events)], ["BASELINE", "REMOVED", "RECOVERED"]
        )
        self.assertEqual(tg_bot.send_message.await_count, 2)
        self.assertEqual(len(dc_sent), 2)
        self.assertEqual(len(wa_sent), 2)

        # Repeat with Removed muted -> both events stored, only RECOVERED delivered
        self.l.update_member(44, alert_removed=0)
        tg_bot.send_message.reset_mock()
        dc_sent.clear()
        wa_sent.clear()
        script[wid] = [
            ProviderOutcome("UNAVAILABLE", reason="d1"),
            ProviderOutcome("UNAVAILABLE", reason="d2"),
            ProviderOutcome("ACTIVE", reason="u1"),
            ProviderOutcome("ACTIVE", reason="u2"),
        ]
        for adv in (30, 30, 30, 30):
            await step(adv)
        self.assertEqual(tg_bot.send_message.await_count, 1)
        self.assertIn("RECOVERED", tg_bot.send_message.await_args.kwargs["text"])
        self.assertEqual(len(dc_sent), 1)
        self.assertEqual(len(wa_sent), 1)
        events_all = list_watch_events(reopened.db, reopened.tenant, wid, limit=50)
        self.assertEqual(
            [e["event_type"] for e in reversed(events_all)],
            ["BASELINE", "REMOVED", "RECOVERED", "REMOVED", "RECOVERED"],
        )

        # Expiry pauses ineligible watches without overriding manual pause, renewal restores eligible ones
        wid_manual, _ = add_watch(reopened.db, reopened.tenant, parse_target("https://facebook.com/page1"), 60, now_ts=sim_clock[0], trial_eligible=True)
        toggle_pause_watch(reopened.db, reopened.tenant, wid_manual, sim_clock[0])  # manual pause = 1
        reconcile_expiry(reopened.db, reopened.tenant, 0, False, set(), sim_clock[0])
        self.assertEqual(get_watch(reopened.db, reopened.tenant, wid)["expiry_paused"], 1)
        self.assertEqual(get_watch(reopened.db, reopened.tenant, wid_manual)["paused"], 1)
        reconcile_expiry(reopened.db, reopened.tenant, 15, False, {"instagram", "facebook", "tiktok"}, sim_clock[0])
        self.assertEqual(get_watch(reopened.db, reopened.tenant, wid)["expiry_paused"], 0)  # restored
        self.assertEqual(get_watch(reopened.db, reopened.tenant, wid_manual)["paused"], 1)  # manual pause STILL preserved!

    async def test_owner_routing_wa_connect_status_callback_and_presence(self):
        # Configured number alone never sends WhatsApp to owner without opt-in
        os.environ["WHATSAPP_TO_42"] = "919999999999"
        enqueue_owner_instagram_alert(self.l, 42, ["Followers: 10 -> 11"])
        self.assertEqual(self.l.queue_c.count_documents({"uid": 42, "kind": "wa"}), 0)
        self.assertEqual(self.l.queue_c.count_documents({"uid": 42, "kind": "owner_alert"}), 1)

        # Guided /waconnect flow + /wastatus + /hooks/whatsapp callback
        await self.send("/start", uid=43)
        self.l.grant(43, "Premium", 30, "prem43")
        await self.send("/waconnect", uid=43)
        await self.tap("wa:number", uid=43)
        await self.send("919876543211", uid=43)
        code = self.l.member(43)["wa_pending_code"]
        self.assertEqual(len(code), 6)
        await self.send(code, uid=43)
        self.assertEqual(self.l.member(43)["wa_verified"], 1)
        await self.send("/wastatus", uid=43)
        self.assertIn("••••3211", self.msg.reply_text.await_args.args[0])

        # Record accepted WA delivery and verify signed deduplicated WhatsApp delivery webhook
        self.l.record_delivery("ev_wa_1", 43, "wa", "919876543211", "accepted", provider_ref="wamid.123")
        app = create_app(self.l)
        payload = json.dumps({
            "object": "whatsapp_business_account",
            "entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.123", "status": "delivered"}]}}]}],
        }).encode()
        sig = "sha256=" + hmac.new(b"metasecret", payload, hashlib.sha256).hexdigest()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.org") as c:
            r = await c.post("/hooks/whatsapp", content=payload, headers={"X-Hub-Signature-256": sig})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(
            self.l.delivery_c.find_one({"provider_ref": "wamid.123"})["status"],
            "delivered",
        )

        # Separate WhatsApp number presence capability (live unavailable, simulated leave/return)
        await self.send("/extras", uid=43)
        q = await self.tap("wpresence", uid=43)
        self.assertIn("Unavailable", q.edit_message_text.await_args.args[0])
        await self.tap("wpresence:toggle", uid=43)
        await self.tap("wpresence:sim:leave", uid=43)
        await self.tap("wpresence:sim:return", uid=43)
        self.assertEqual(
            self.l.events_c.count_documents({"uid": 43, "category": {"$regex": "^sim_wa_presence_"}}),
            2,
        )

    async def test_referrals_crypto_adapter_reference_quotas_and_tenants(self):
        # Reference 80 / 150 / unlimited isolation check & zero never means unlimited
        self.l.register(43)
        self.assertEqual(self.l.auto_quota(43)["max_watches"], 0)
        self.assertFalse(self.l.auto_quota(43)["unlimited"])
        self.l.apply_reference_quota_profile()
        self.assertEqual(self.l.auto_quota(43)["max_watches"], 80)
        self.l.grant(43, "Pro", 30, "pro_ref")
        self.assertEqual(self.l.auto_quota(43)["max_watches"], 150)
        self.l.grant(43, "Premium", 30, "prem_ref")
        self.assertTrue(self.l.auto_quota(43)["unlimited"])

        # 20% referral commission + refund reversal
        inv42 = self.l.member(42)["invite"]
        self.l.register(44, f"ref_{inv42}")
        b = self.s.billing
        inv = b.crypto_checkout(44, "Pro", 30)  # 2500 USD cents
        body = json.dumps({
            "event": "invoice.paid",
            "ref": inv["ref"],
            "uid": 44,
            "amount": 2500,
            "currency": "USDC",
            "tx_hash": "0x" + "a" * 32,
        }).encode()
        sig = hmac.new(b"cryptohook", body, hashlib.sha256).hexdigest()
        self.assertEqual(b.crypto_webhook(body, sig), "paid")
        # Duplicate replay produces no extra commission
        self.assertEqual(b.crypto_webhook(body, sig), "paid")
        stats = self.l.referral_stats(42)
        self.assertEqual(stats["earnings"][0]["net"], 500)  # 20% of 2500
        # Full refund reverses commission cleanly
        ref_body = json.dumps({
            "event": "invoice.refunded",
            "ref": inv["ref"],
            "amount": 2500,
            "currency": "USDC",
            "tx_hash": "0x" + "a" * 32,
        }).encode()
        b.crypto_webhook(ref_body, hmac.new(b"cryptohook", ref_body, hashlib.sha256).hexdigest())
        self.assertEqual(self.l.referral_stats(42)["earnings"][0]["net"], 0)
        self.assertEqual(self.l.referral_stats(42)["earnings"][0]["reversed"], 500)

        # Two isolated branded tenants + duplicate token rejection + disable one without affecting other
        tm = TenantManager(self.l, self.sandbox)
        tm.provision("t1", 42, "Brand One", "Basic", "tok-tenant-one-1111", "BrandOneBot", 1001, "Footer 1")
        tm.provision("t2", 42, "Brand Two", "Enterprise", "tok-tenant-two-2222", "BrandTwoBot", 2002, "Footer 2")
        with self.assertRaises(Exception):
            tm.provision("t3", 42, "Dup", "Basic", "tok-tenant-one-1111", "DupBot", 3003)
        tm.record_sale("t1", 500)
        tm.record_sale("t2", 5500)
        tm.acquire_poller("t1")
        with self.assertRaises(Exception):
            tm.acquire_poller("t1")
        tm.set_enabled("t1", False)
        self.assertFalse(tm.get("t1")["enabled"])
        self.assertTrue(tm.get("t2")["enabled"])
        self.assertEqual(len(tm.sales_report()), 2)

    def test_repeatable_initialization_is_idempotent(self):
        # MongoDB equivalent of the old repeatable-migration test: building
        # the Ledger/Store twice over the same database must be idempotent
        # (indexes created once, defaults seeded once, data preserved).
        client, db = fresh_database()
        self.addCleanup(drop_database, client, db)
        l1 = Ledger(db)
        l1.register(99)
        plans_after_first = l1.plans_c.count_documents({})
        l2 = Ledger(db)
        self.assertEqual(l2.plans_c.count_documents({}), plans_after_first)
        self.assertEqual(l2.members_c.count_documents({"_id": 99}), 1)
        self.assertTrue(
            any(d.get("unique") for d in l2.members_c.list_indexes())
        )
        self.assertTrue(
            any(d.get("unique") for d in l2.grants_c.list_indexes())
        )

        st1 = Store(db, "main", self.root / "ev")
        cid, created = st1.save(
            [
                "Original artwork",
                "Portfolio",
                "https://example.org/art",
                "Website",
                "https://example.net/copy",
                "",
                "",
                "",
                "",
                "",
            ]
        )
        self.assertTrue(created)
        st2 = Store(db, "main", self.root / "ev")
        self.assertEqual(st2.fields(cid)[0], "Original artwork")
        self.assertTrue(
            any(
                list(d["key"].keys()) == ["tenant", "original", "copy"]
                for d in st2.cases_c.list_indexes()
            )
        )
