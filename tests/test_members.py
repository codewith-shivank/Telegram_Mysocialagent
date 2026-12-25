import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from evidence_store import Store
from membership import DAY, DEFAULTS, Denied, Ledger, now
from telegram_evidence import Interface, PublicRouter
from tests.mongo_fixture import drop_database, fresh_database
from workers import backup, deliver, linked


class Members(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(
            os.environ, {"TESTER_IDS": "43", "PUBLIC_LAUNCH_APPROVED": "false"}, clear=True
        )
        env.start()
        self.addCleanup(env.stop)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.mongo_client, self.mongo_db = fresh_database()
        self.addCleanup(drop_database, self.mongo_client, self.mongo_db)
        self.l = l = Ledger(self.mongo_db)
        self.store = Store(self.mongo_db, "main", self.root / "evidence")
        self.router = PublicRouter(Interface(self.store, 42, UTC), self.root / "users", UTC)
        self.addCleanup(self.router.close)
        self.s = self.router.connect(l)
        from billing import Billing

        self.s.billing = Billing(l)
        self.ui = self.router.user_interface(43)
        self.ctx = NS(bot=AsyncMock(), user_data={})
        self.ctx.bot.username = "myTestBot"
        self.msg = NS(text="", photo=[], reply_text=AsyncMock(), reply_photo=AsyncMock())
        self.u = NS(
            effective_user=NS(id=43),
            effective_chat=NS(id=43, type="private"),
            effective_message=self.msg,
            callback_query=None,
        )
        l.register(42)
        l.register(43, "ref_" + l.member(42)["invite"])

    async def send(self, t):
        self.msg.text = t
        await self.router.handle(self.u, self.ctx)

    async def tap(self, action):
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

    async def test_admin_support_broadcast_and_forged_callbacks(self):
        await self.send("/support")
        await self.send("Please check my order.")
        await self.send("/notifications")
        await self.tap("togglenews")
        await self.tap("ops:block:43")
        self.assertTrue(self.l.member(43)["news"])
        self.assertFalse(self.l.member(43)["blocked"])
        self.u.effective_chat.id = self.u.effective_user.id = 42
        await self.send("/admin")
        await self.tap("ops:support")
        await self.tap("ops:reply:1")
        await self.send("Received.")
        self.assertEqual(self.l.tickets_c.find_one({})["answer"], "Received.")
        await self.tap("admin")
        await self.tap("ops:broadcast")
        await self.send("Release news")
        self.assertEqual(self.l.queue_c.count_documents({}), 1)
        await self.tap("ops:send")
        self.assertEqual(
            self.l.queue_c.find_one({"kind": "news"})["body"], "Release news"
        )
        await self.tap("admin")
        await self.tap("ops:users")
        await self.tap("ops:user:43")
        await self.tap("ops:block:43")
        await self.send("CONFIRM")
        self.assertTrue(self.l.member(43)["blocked"])

    async def test_commands_cover_public_and_owner(self):
        from member_panels import COMMANDS
        from northstar_panels import OWNER_COMMANDS

        self.u.effective_chat.id = self.u.effective_user.id = 42
        for command in set(OWNER_COMMANDS) | set(COMMANDS):
            self.router.admin_ui.recent.clear()
            self.msg.reply_text.reset_mock()
            self.msg.reply_photo.reset_mock()
            await self.send("/" + command)
            self.assertTrue(
                self.msg.reply_text.await_count or self.msg.reply_photo.await_count, command
            )
            for item in (self.msg.reply_text, self.msg.reply_photo):
                if item.await_args:
                    markup = item.await_args.kwargs.get("reply_markup")
                    if markup:
                        for row in markup.inline_keyboard:
                            for button in row:
                                self.assertLessEqual(len((button.callback_data or "").encode()), 64)

    async def test_access_gate_quota_and_paging(self):
        self.u.effective_chat.id = self.u.effective_user.id = 45
        await self.send("/start")
        self.msg.reply_photo.assert_not_awaited()
        self.u.effective_chat.id = self.u.effective_user.id = 43
        with self.assertRaises(Denied):
            self.l.check(self.ui, "mib", 25 * 1048576 + 1)
        for i in range(24):
            self.ui.store.observe("a" + str(i), "ACTIVE")
        await self.send("/list")
        self.assertIn("watch:monitor:20", self.ctx.user_data["allowed"])
        query = await self.tap("watch:monitor:20")
        self.assertIn("@a9", query.edit_message_text.await_args.args[0])

    async def test_quota_commands_and_private_admin(self):
        for i in range(6):
            await self.send(f"/add @u{i}")
        self.assertEqual(self.l.usage(self.ui)[0], 5)
        self.assertIn("limit", self.msg.reply_text.await_args.args[0])
        await self.send("/add @U1 ACTIVE")
        self.assertEqual(self.ui.store.dashboard()[2][1][1], "ACTIVE")
        await self.send("/plans")
        self.assertIn("Basic", self.msg.reply_photo.await_args.kwargs["caption"])
        await self.send("/admin")
        self.assertIn("Owner", self.msg.reply_text.await_args.args[0])
        self.u.effective_chat.id = self.u.effective_user.id = 42
        await self.send("/admin")
        self.assertIn("registered", self.msg.reply_text.await_args.args[0])

    def test_terms_intervals_and_expiry(self):
        self.assertEqual(self.l.register(43, "instagram")["ref"], 42)
        self.l.grant(43, "Pro", 30, "one")
        self.l.grant(43, "Premium", 30, "two")
        self.l.grant(43, "Pro", 30, "three")
        os.environ.update(IG_ACCOUNT_43="123", IG_TOKEN_43="local")
        self.assertEqual(linked(self.l, 43, self.ui.store).interval, 900)
        with patch("membership.now", return_value=now() + 31 * DAY):
            self.assertEqual(self.l.access(43)["tier"], "Pro")
            self.assertEqual(linked(self.l, 43, self.ui.store).interval, 3600)
        with patch("membership.now", return_value=now() + 61 * DAY):
            self.assertFalse(linked(self.l, 43, self.ui.store).enabled)
            self.assertEqual(self.l.access(43)["tier"], "Basic")

    def test_last_coupon_concurrent(self):
        self.l.coupon("DEMO", "Pro", 5, 1, 7)

        def use(uid):
            l = Ledger(self.mongo_db)
            try:
                l.redeem(uid, "DEMO")
                return 1
            except Denied:
                return 0

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(use, [42, 43])), 1)
        self.assertEqual(self.l.coupons_c.find_one({})["remaining"], 0)

    async def test_priority_retry_reminder(self):
        self.l.grant(43, "Premium", 1, "test")
        self.l.enqueue(42, "normal")
        self.l.reminders()
        self.l.reminders()
        self.assertEqual(self.l.queue_c.count_documents({}), 2)
        self.ctx.bot.send_message.side_effect = TimeoutError
        await deliver(self.l, self.ctx.bot, 42)
        self.assertEqual(self.ctx.bot.send_message.await_args.kwargs["chat_id"], 43)
        self.assertEqual(self.l.queue_c.find_one({"uid": 43})["attempts"], 1)

    def test_backup_and_configuration(self):
        self.l.configure("Basic", [7, *DEFAULTS[0][1:]])
        with self.assertRaises(Denied):
            self.l.configure("Basic", [7, *DEFAULTS[0][1:-1], 1])
        backup(self.root, self.store.root, self.mongo_db)
        snapshot = next((self.root / "backups").glob("daily-*"))
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO((snapshot / "mongodb.zip").read_bytes())) as archive:
            self.assertIsNone(archive.testzip())
            members = b"".join(
                archive.read(name)
                for name in archive.namelist()
                if name.endswith("/members.jsonl")
            )
        self.assertIn(b'"_id": 43', members)
        self.assertEqual(self.l.access(43)["targets"], 7)
