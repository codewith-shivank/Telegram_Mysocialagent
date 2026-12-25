"""Regression tests for provider authorization, SSRF, sandbox gating and worker hardening."""

import asyncio
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx

from billing import Billing
from evidence_store import Store
from i18n import LANGUAGES, STRINGS
from membership import Denied, Ledger, now
from portal import create_app
from providers import SafePinnedTransport, check_reddit_post, platform_capabilities, run_provider_check
from telegram_evidence import Interface, PublicRouter
from tests.mongo_fixture import drop_database, fresh_database
from watches import add_watch, parse_target
from workers import backup, deliver


class ProviderHardening(unittest.IsolatedAsyncioTestCase):
    async def test_instagram_profile_check_matches_watched_handle(self):
        owner = {"id": "12345", "username": "owner_account", "followers_count": 100,
                 "follows_count": 10, "media_count": 5}
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(200, json=owner)

        env = {"INSTAGRAM_ACCESS_TOKEN": "token", "INSTAGRAM_API_VERSION": "v24.0"}
        transport = httpx.MockTransport(handler)
        for handle, expected_state, expected_reason in (
            ("owner_account", "ACTIVE", "ig_graph_ok"),
            ("someone_else", "UNSUPPORTED", "instagram_target_not_authorized"),
        ):
            parsed = parse_target(f"https://instagram.com/{handle}", "instagram", "profile")
            watch = dict(parsed, id=1)
            outcome, _ = await run_provider_check(watch, env=env, web_transport=transport)
            self.assertEqual(outcome.state, expected_state)
            self.assertEqual(outcome.reason, expected_reason)
        self.assertEqual(len(calls), 2)
        self.assertTrue(platform_capabilities("instagram", "profile", env)[0])
        self.assertFalse(platform_capabilities("facebook", "page", {"FACEBOOK_ACCESS_TOKEN": "x"})[0])
        self.assertFalse(platform_capabilities("tiktok", "profile", {"TIKTOK_ACCESS_TOKEN": "x"})[0])
        self.assertFalse(platform_capabilities("whatsapp_presence", "number", {"WHATSAPP_PRESENCE_PROVIDER": "x"})[0])

    async def test_safe_pinned_transport_pins_https_and_keeps_sni(self):
        captured = {}

        async def fake_request(self, request):
            captured["url"] = str(request.url)
            captured["host"] = request.headers.get("host")
            captured["sni"] = request.extensions.get("sni_hostname")
            return httpx.Response(200, text="ok")

        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", fake_request):
            transport = SafePinnedTransport("93.184.216.34")
            request = httpx.Request("GET", "https://example.org/page", headers={"Host": "example.org"})
            response = await transport.handle_async_request(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["url"], "https://93.184.216.34/page")
        self.assertEqual(captured["host"], "example.org")
        self.assertEqual(captured["sni"], "example.org")

    async def test_reddit_redirect_to_private_ip_is_blocked(self):
        async def resolver(host, port):
            ip = "93.184.216.34" if host == "www.reddit.com" else "127.0.0.1"
            return [(2, 1, 6, "", (ip, port))]

        seen = []

        async def fake_request(self, request):
            seen.append((str(request.url.host), request.extensions.get("sni_hostname")))
            return httpx.Response(302, headers={"Location": "http://internal.local/secret"})

        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", fake_request):
            outcome = await check_reddit_post(
                "https://www.reddit.com/r/test/comments/abc/title/", resolver=resolver
            )
        self.assertEqual(outcome.state, "UNKNOWN")
        self.assertEqual(outcome.reason, "blocked_or_unresolvable_host")
        self.assertEqual(seen, [("93.184.216.34", "www.reddit.com")])


class WorkspaceHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"TESTER_IDS": "43", "PUBLIC_LAUNCH_APPROVED": "false"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.mongo_client, self.mongo_db = fresh_database()
        self.addCleanup(drop_database, self.mongo_client, self.mongo_db)
        self.l = Ledger(self.mongo_db)
        self.store = Store(self.mongo_db, "main", self.root / "evidence")
        self.router = PublicRouter(Interface(self.store, 42, UTC), self.root / "users", UTC)
        self.addCleanup(self.router.close)
        self.s = self.router.connect(self.l)
        self.s.billing = Billing(self.l)
        self.ctx = NS(bot=AsyncMock(), user_data={})
        self.ctx.bot.username = "myTestBot"
        self.msg = NS(text="", photo=[], chat=NS(id=43, type="private"),
                      reply_text=AsyncMock(), reply_photo=AsyncMock(), reply_document=AsyncMock())
        self.u = NS(effective_user=NS(id=43), effective_chat=NS(id=43, type="private"),
                    effective_message=self.msg, callback_query=None)
        self.l.register(42)
        self.l.register(43)

    async def send(self, text, uid=43):
        self.u.effective_user.id = uid
        self.u.effective_chat = NS(id=uid, type="private")
        self.msg.chat = self.u.effective_chat
        self.msg.text = text
        await self.router.handle(self.u, self.ctx)

    async def tap(self, action, uid=43):
        self.u.effective_user.id = uid
        self.u.effective_chat = NS(id=uid, type="private")
        query = NS(answer=AsyncMock(), edit_message_text=AsyncMock(), edit_message_media=AsyncMock(),
                   edit_message_caption=AsyncMock(), edit_message_reply_markup=AsyncMock(),
                   data=self.ctx.user_data["stamp"] + "|" + action)
        self.u.callback_query = query
        try:
            await self.router.handle(self.u, self.ctx)
        finally:
            self.u.callback_query = None
        return query

    async def test_sandbox_gates_whatsapp_and_tenant_demo(self):
        self.l.grant(43, "Premium", 30, "premium43")
        await self.send("/waconnect")
        await self.tap("wa:number")
        self.assertIn("sandbox-only", self.msg.reply_text.await_args.args[0])
        self.assertFalse(self.l.member(43)["wa_pending_code"])
        await self.send("/extras")
        q = await self.tap("custombot")
        markup = str(q.edit_message_text.await_args.kwargs["reply_markup"])
        self.assertNotIn("custombot:demo", markup)
        self.assertNotIn("tenant:sales", markup)
        ui = self.router.user_interface(43)
        show = AsyncMock()
        with self.assertRaises(Denied):
            await self.s.handle(ui, "custombot:demo", "", self.ctx, show)
        with self.assertRaises(Denied):
            await self.s.handle(ui, "tenant:sales", "", self.ctx, show)
        self.assertEqual(self.s.tenants.list_tenants(), [])

        # SIMULATOR_ENABLED alone (e.g. in a live deployment) must stay inert:
        # sandbox flows also require PAYMENTS_MODE=test. See member_panels.
        with patch.dict(os.environ, {"SIMULATOR_ENABLED": "true", "PAYMENTS_MODE": "live"}):
            await self.send("/waconnect")
            await self.tap("wa:number")
            self.assertIn("sandbox-only", self.msg.reply_text.await_args.args[0])
            self.assertFalse(self.l.member(43)["wa_pending_code"])
        with patch.dict(
            os.environ, {"SIMULATOR_ENABLED": "true", "PAYMENTS_MODE": "test"}
        ):
            await self.send("/waconnect")
            await self.tap("wa:number")
            await self.send("919876543210")
            self.assertEqual(len(self.l.member(43)["wa_pending_code"]), 6)
            await self.send("/extras")
            await self.tap("custombot")
            await self.tap("custombot:demo")
            self.assertEqual(len(self.s.tenants.list_tenants()), 2)

    def test_tenant_sales_report_scoped_to_owner(self):
        tm = self.s.tenants
        tm.provision("owner_brand", 42, "Owner Brand", "Basic", "token-owner-0001", "OwnerBot", 1001)
        tm.provision("member_brand", 43, "Member Brand", "Basic", "token-member-0001", "MemberBot", 1002)
        tm.record_sale("owner_brand", 500)
        tm.record_sale("member_brand", 900)
        self.assertEqual(len(tm.sales_report()), 2)
        self.assertEqual([r["tenant_id"] for r in tm.sales_report(owner_uid=43)], ["member_brand"])
        with self.assertRaises(Denied):
            tm.sales_report("owner_brand", owner_uid=43)

    async def test_admin_queue_review_for_ambiguous_timeouts(self):
        self.l.grant(43, "Premium", 30, "premium43")
        self.l.update_member(43, wa=1, wa_verified=1, wa_number="919876543210")
        self.l.enqueue(43, "Alert body", "wa", tag="wa:watch:43:1")
        with patch.dict(os.environ, {"WHATSAPP_TOKEN": "tok", "WHATSAPP_PHONE_ID": "123", "WHATSAPP_TEMPLATE": "tpl"}):
            with patch("workers.whatsapp", new=AsyncMock(side_effect=asyncio.TimeoutError)):
                await deliver(self.l, AsyncMock(), 42)
        row = self.l.queue_c.find_one({})
        self.assertEqual((row["done"], row["attempts"]), (-1, 1))
        logs = list(self.l.delivery_c.find({}))
        self.assertEqual(len(logs), 1)
        self.assertEqual((logs[0]["status"], logs[0]["dest_masked"], logs[0]["error_code"]),
                         ("timeout_review", "••••3210", "timeout"))

        await self.send("/admin", uid=42)
        q = await self.tap("ops:queue", uid=42)
        self.assertIn("Alert body", q.edit_message_text.await_args.args[0])
        await self.tap(f"ops:qretry:{row['id']}", uid=42)
        self.assertEqual(self.l.queue_c.find_one({"_id": row["_id"]})["done"], 0)
        self.l.enqueue(43, "Second alert", "wa", tag="wa:watch:43:3")
        with patch("workers.whatsapp", new=AsyncMock(side_effect=asyncio.TimeoutError)):
            await deliver(self.l, AsyncMock(), 42)
        second = self.l.queue_c.find_one({"done": -1})["id"]
        await self.tap("admin", uid=42)
        await self.tap("ops:queue", uid=42)
        await self.tap(f"ops:qdrop:{second}", uid=42)
        self.assertEqual(self.l.queue_c.find_one({"id": second})["done"], 2)

    async def test_delivery_failure_logs_actual_destination(self):
        self.l.grant(43, "Premium", 30, "premium43")
        self.l.update_member(43, wa=1, wa_verified=1, wa_number="919876543210")
        self.l.enqueue(43, "Alert body", "wa", tag="wa:watch:43:2")
        with patch.dict(os.environ, {"WHATSAPP_TOKEN": "tok", "WHATSAPP_PHONE_ID": "123", "WHATSAPP_TEMPLATE": "tpl"}):
            with patch("workers.whatsapp", new=AsyncMock(side_effect=RuntimeError("network"))):
                await deliver(self.l, AsyncMock(), 42)
        logs = list(self.l.delivery_c.find({}))
        self.assertEqual(len(logs), 1)
        self.assertEqual((logs[0]["dest_masked"], logs[0]["status"], logs[0]["attempts"]),
                         ("••••3210", "failed", 1))

    def test_backup_with_custom_paths_outside_ledger_folder(self):
        external = self.root.parent / ("external-" + self.root.name)
        external.mkdir()
        self.addCleanup(lambda: __import__("shutil").rmtree(external, ignore_errors=True))
        custom_evidence = external / "owner-files"
        case_dir = custom_evidence / ("a" * 32)
        case_dir.mkdir(parents=True)
        (case_dir / "note.txt").write_text("evidence", encoding="utf-8")

        backup(self.root, custom_evidence, self.mongo_db)
        snapshots = list((self.root / "backups").glob("daily-*"))
        self.assertEqual(len(snapshots), 1)
        snap = snapshots[0]
        self.assertTrue((snap / "mongodb.zip").is_file())
        self.assertTrue((snap / ("evidence/owner/" + "a" * 32 + "/note.txt")).is_file())

    def test_usage_and_exact_quota(self):
        ui = self.router.user_interface(43)
        self.assertEqual(self.l.usage(ui)[2], 0)  # missing evidence directory is tolerated
        ui.store.root.mkdir(parents=True, exist_ok=True)
        case_dir = ui.store.root / ("b" * 32)
        case_dir.mkdir()
        (case_dir / "pad.txt").write_bytes(b"x" * 1048576)
        ui.store.cases_c.insert_one(
            {"_id": "b" * 32, "tenant": ui.store.tenant, "fields": [], "created": now(), "status": "Draft"}
        )
        ui.store.evidence_c.insert_one(
            {
                "_id": "e1",
                "tenant": ui.store.tenant,
                "cid": "b" * 32,
                "name": "pad.txt",
                "received": "now",
                "bytes": 1048576,
                "sha256": hashlib.sha256(b"x" * 1048576).hexdigest(),
                "path": "pad.txt",
            }
        )
        self.l.plans_c.update_one({"_id": "Basic"}, {"$set": {"mib": 1}})
        self.l.check(ui, "mib", 0)  # exact quota is allowed
        with self.assertRaises(Denied):
            self.l.check(ui, "mib", 1)

    def test_public_router_inflight_pin_prevents_eviction(self):
        router = PublicRouter(Interface(self.store, 42, UTC), self.root / "users", UTC)
        self.addCleanup(router.close)
        first = 1000
        for uid in range(first, first + 64):
            router.user_interface(uid)
        router.pin(first)
        new_ui = router.user_interface(first + 64)
        # Pinned workspace is not evicted; the MongoDB client is shared and
        # stays usable for every cached interface.
        self.assertIn(first, router.users)
        self.assertIs(router.db, new_ui.store.db)
        router.unpin(first)
        router.user_interface(first + 65)
        self.assertNotIn(first, router.users)
        # Eviction only drops the cache entry: the workspace data persists.
        reopened = router.user_interface(first)
        self.assertEqual(reopened.store.tenant, f"user:{first}")

    async def test_stale_watch_callback_returns_invalid_input(self):
        parsed = parse_target("https://instagram.com/linked_user", "instagram", "profile")
        ui = self.router.user_interface(43)
        wid, _ = add_watch(ui.store.db, ui.store.tenant, parsed, 900, now())
        await self.send("/monitor")
        ui.store.db["watches"].delete_one({"tenant": ui.store.tenant, "id": wid})
        await self.tap(f"wd:{wid}")
        self.assertIn("Invalid input", self.msg.reply_text.await_args.args[0])


class PortalHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            {
                "PAYMENTS_MODE": "test",
                "RAZORPAY_ENABLED": "true",
                "STARS_ENABLED": "true",
                "RAZORPAY_KEY_ID": "rzp_test_fixture",
                "RAZORPAY_KEY_SECRET": "secret",
                "RAZORPAY_WEBHOOK_SECRET": "hook",
                "PORTAL_ORIGIN": "https://example.org",
                "META_APP_SECRET": "metasecret",
                "META_VERIFY_TOKEN": "verify",
                "WHATSAPP_TOKEN": "watok",
                "WHATSAPP_PHONE_ID": "123456",
                "WHATSAPP_TEMPLATE": "tpl",
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.mongo_client, self.mongo_db = fresh_database()
        self.addCleanup(drop_database, self.mongo_client, self.mongo_db)
        self.l = Ledger(self.mongo_db)
        self.l.register(43)
        self.app = create_app(self.l)

    async def test_policy_html_escaped_and_root_get_only(self):
        from member_panels import POLICIES

        with patch.dict(POLICIES, {"terms": "<script>alert(1)</script> & more"}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="https://example.org"
            ) as client:
                r = await client.get("/", headers={"Host": "example.org"})
                self.assertEqual(r.status_code, 200)
                self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; more", r.text)
                self.assertNotIn("<script>alert(1)</script>", r.text)
                post = await client.post("/", headers={"Host": "example.org", "Origin": "https://example.org"})
                self.assertEqual(post.status_code, 405)

    async def test_whatsapp_status_webhook_updates_and_deduplicates(self):
        self.l.record_delivery("ev_wa_1", 43, "wa", "919876543210", "accepted", provider_ref="wamid.123")
        payload = json.dumps({
            "object": "whatsapp_business_account",
            "entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.123", "status": "delivered"}]}}]}],
        }).encode()
        sig = "sha256=" + hmac.new(b"metasecret", payload, hashlib.sha256).hexdigest()
        headers = {"X-Hub-Signature-256": sig}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://example.org"
        ) as client:
            for _ in range(2):
                r = await client.post("/hooks/whatsapp", content=payload, headers=headers)
                self.assertEqual(r.status_code, 200)
        self.assertEqual(
            self.l.delivery_c.find_one({"provider_ref": "wamid.123"})["status"],
            "delivered",
        )
        self.assertEqual(self.l.db["wa_events"].count_documents({}), 1)

    def test_i18n_key_parity(self):
        base = set(STRINGS["en"])
        for lang in LANGUAGES:
            self.assertEqual(set(STRINGS[lang]), base, lang)


class CliHardening(unittest.TestCase):
    def setUp(self):
        self.mongo_client, self.mongo_db = fresh_database()
        self.addCleanup(drop_database, self.mongo_client, self.mongo_db)
        self.real_server = not type(self.mongo_client).__module__.startswith("mongomock")

    def test_bot_env_file_hashonored_by_health_and_verify_evidence(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        (root / "files").mkdir()
        env_file = root / "sandbox.env"
        env = dict(os.environ, BOT_ENV_FILE=str(env_file))
        if self.real_server:
            # Shared server: seed heartbeats, then point the subprocesses at
            # the same database purely through the alternate env file.
            ledger = Ledger(self.mongo_db)
            ledger.set_health("dispatcher")
            ledger.set_health("scheduler")
            env_file.write_text(
                f"MONGODB_URI={os.environ['MONGODB_URI']}\n"
                f"MONGODB_DB={self.mongo_db.name}\n"
                f"EVIDENCE_DIRECTORY={root / 'files'}\n",
                encoding="utf-8-sig",
            )
            env.pop("MONGODB_URI", None)
            env.pop("MONGODB_DB", None)
            health = subprocess.run([sys.executable, "health.py"], env=env, capture_output=True, text=True)
            self.assertEqual(health.returncode, 0, health.stderr)
        else:
            # mongomock cannot be shared across processes, so run the same
            # CLI modules in-process with the fixture client injected while
            # BOT_ENV_FILE still supplies the configuration. The subprocess
            # end-to-end path above runs in CI against the real server.
            import contextlib
            import importlib
            import io

            import health as health_module

            verify_module = importlib.import_module("verify-evidence")
            Ledger(self.mongo_db).set_health("dispatcher")
            Ledger(self.mongo_db).set_health("scheduler")
            env_file.write_text(
                "MONGODB_URI=mongodb://127.0.0.1:27017\n"
                f"MONGODB_DB={self.mongo_db.name}\n"
                f"EVIDENCE_DIRECTORY={root / 'files'}\n",
                encoding="utf-8-sig",
            )
            with patch.dict(os.environ, {"BOT_ENV_FILE": str(env_file)}, clear=True), \
                patch.object(health_module, "get_database", return_value=self.mongo_db), \
                patch.object(verify_module, "get_database", return_value=self.mongo_db):
                self.assertTrue(health_module.healthy())
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(verify_module.main(), 0)
            self.assertIn("attachments checked: 0", output.getvalue())
            return
        verify = subprocess.run([sys.executable, "verify-evidence.py"], env=env, capture_output=True, text=True)
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertIn("attachments checked: 0", verify.stdout)

    def test_cli_reports_safe_error_category(self):
        env = dict(os.environ, TELEGRAM_BOT_TOKEN="bad", TELEGRAM_ADMIN_ID="42")
        env.pop("MONGODB_URI", None)
        env.pop("MONGODB_DB", None)
        env.pop("BOT_ENV_FILE", None)
        result = subprocess.run([sys.executable, "telegram_evidence.py"], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Startup or polling failed (MongoUnavailable).", result.stderr)
        self.assertNotIn("bad", result.stderr)
