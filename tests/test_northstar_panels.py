import os
import tempfile
import unittest
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from evidence_store import Store
from telegram_evidence import Interface
from tests.mongo_fixture import drop_database, fresh_database


class Panels(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mongo_client, self.mongo_db = fresh_database()
        self.store = Store(self.mongo_db, "main", root / "evidence")
        self.ui = Interface(self.store, 42, UTC)
        self.ctx = SimpleNamespace(user_data={}, bot=AsyncMock())
        self.show = AsyncMock()

    def tearDown(self):
        drop_database(self.mongo_client, self.mongo_db)
        self.tmp.cleanup()

    async def handle(self, action):
        return await self.ui.panels.handle(action, self.ctx, self.show)

    async def test_config_saved_only_after_success_and_persists(self):
        await self.handle("cfg:toggle:add")
        await self.handle("cfg:interval:60")
        self.assertIsNone(self.ui.panels.get("commands", None))
        self.ctx.bot.set_my_commands.side_effect = RuntimeError("secret")
        await self.handle("cfg:save")
        self.assertIsNone(self.ui.panels.get("commands", None))
        self.assertNotIn("secret", self.show.await_args.args[0])
        self.ctx.bot.set_my_commands.side_effect = None
        await self.handle("cfg:save")
        restored = Interface(self.store, 42, UTC)
        self.assertNotIn("add", restored.panels.get("commands", []))
        self.assertEqual(restored.panels.get("interval", 0), 60)
        self.assertEqual(self.ctx.bot.set_my_commands.await_args.kwargs["scope"].chat_id, 42)

    async def test_reset_keeps_navigation_and_exports_payload(self):
        await self.handle("cfg:toggle:start")
        self.assertIn("start", self.ctx.user_data["command_draft"]["commands"])
        await self.handle("cfg:toggle:list")
        await self.handle("cfg:reset")
        caption, buttons = self.show.await_args.args
        self.assertIn("18 / 18", caption)
        self.assertIn("list - View monitored targets", caption)
        self.assertIn("meta - Prepare a Meta support draft", caption)
        self.assertLessEqual(len(caption.encode("utf-16-le")), 2048)
        self.assertNotIn("▣ Copy Payload", dict(buttons))
        self.ctx.user_data["command_draft"]["commands"] = ["start", "list", "cmd"]
        await self.handle("cmd")
        payload = dict(self.show.await_args.args[1])["▣ Copy Payload"]
        self.assertTrue(payload.startswith("copy:start - "))
        self.assertIn("list - View monitored targets", payload)
        self.assertLessEqual(len(payload[5:]), 256)

    async def test_guest_menu_excludes_owner_tools_and_keeps_navigation(self):
        self.ui.allow_meta = False
        await self.handle("cfg:toggle:meta")
        await self.handle("cfg:toggle:recover")
        await self.handle("cfg:save")
        commands = self.ctx.bot.set_my_commands.await_args.args[0]
        names = {cmd.command for cmd in commands}
        self.assertEqual(len(names), 16)
        self.assertTrue({"start", "cmd", "status", "newcase", "export", "settings", "logs"} <= names)
        self.assertFalse({"meta", "recover"} & names)

    async def test_recovery_redacts_and_restricts_secrets(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123456:" + "x" * 30, "TELEGRAM_ADMIN_ID": "42"}):
            await self.handle("env:validate")
            self.assertNotIn("x" * 30, str(self.show.await_args))
            self.assertIn("TELEGRAM_BOT_TOKEN=\n", dict(self.show.await_args.args[1])["▣ Copy .env"])
        self.ctx.bot.get_me.side_effect = RuntimeError("secret credential URL")
        await self.handle("env:ping")
        self.assertIn("ping failed", self.show.await_args.args[0])
        self.assertNotIn("secret credential", str(self.ui.panels.events))
        self.ui.allow_meta = False
        self.ctx.bot.get_me.reset_mock()
        await self.handle("env:ping")
        self.ctx.bot.get_me.assert_not_awaited()
        self.assertIn("owner only", self.show.await_args.args[0])

    async def test_diagnostics_filter_clear_and_user_isolation(self):
        self.ui.panels.event("ERR", "Test failure")
        self.ui.panels.event("INFO", "Test success")
        await self.handle("log:filter:ERR")
        self.assertIn("Test failure", self.show.await_args.args[0])
        self.assertNotIn("Test success", self.show.await_args.args[0])
        await self.handle("log:clear")
        self.assertEqual(len(self.ui.panels.events), 0)
        await self.handle("log:check")
        self.assertIn("Database OK", self.show.await_args.args[0])
        other_store = Store(self.mongo_db, "user:43", Path(self.tmp.name) / "other")
        other = Interface(other_store, 43, UTC, allow_meta=False, allow_linked_instagram=False)
        self.ui.panels.put("interval", 60)
        self.assertEqual(other.panels.get("interval", 30), 30)
        self.assertEqual(len(other.panels.events), 0)

    async def test_muted_alerts_skip_delivery_without_stopping_checks(self):
        import asyncio
        await self.handle("notify:toggle")
        self.assertFalse(self.ui.panels.get("notifications", True))
        with patch.object(self.ui.instagram, "check", AsyncMock(return_value=("OK", ({}, ["Changed"])))), patch("instagram_monitor.asyncio.sleep", AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await self.ui.instagram.run(self.ctx.bot, 42, lambda: self.ui.panels.get("notifications", True))
        self.ctx.bot.send_message.assert_not_awaited()
        await self.handle("notify:toggle")
        self.assertTrue(self.ui.panels.get("notifications", False))
