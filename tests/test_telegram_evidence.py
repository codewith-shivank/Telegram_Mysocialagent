import hashlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from evidence_store import Store, identity, normalized
from telegram_evidence import Interface, authorized, credentials

VALUES = [
    "Test case",
    "YouTube",
    "https://youtu.be/abc?t=15",
    "Instagram",
    "https://www.instagram.com/reel/A1/?igsh=abc",
    "",
    "",
    "Same opening sequence",
    "",
    "",
]


class Workflow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = root / "cases.db"
        self.store = Store(self.db, root / "files")
        self.ui = Interface(self.store, 42, UTC)
        self.msg = NS(
            reply_photo=AsyncMock(),
            reply_text=AsyncMock(),
            reply_document=AsyncMock(),
            text=None,
            photo=[],
            document=None,
            video=None,
        )
        self.u = NS(
            effective_chat=NS(type="private", id=42),
            effective_user=NS(id=42),
            effective_message=self.msg,
            callback_query=None,
        )
        self.ctx = NS(user_data={}, bot=AsyncMock())

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    async def send(self, value, callback=False):
        self.msg.text = value
        self.u.callback_query = (
            NS(
                answer=AsyncMock(),
                edit_message_text=AsyncMock(),
                edit_message_caption=AsyncMock(),
                edit_message_media=AsyncMock(),
                edit_message_reply_markup=AsyncMock(),
                data=self.ctx.user_data.get("stamp", "") + "|" + value,
            )
            if callback
            else None
        )
        await self.ui.handle(self.u, self.ctx)

    async def test_northstar_monitor_commands_and_direct_target_actions(self):
        await self.send("/start")
        panel = self.msg.reply_photo.await_args.kwargs["caption"]
        self.assertIn("Welcome to your Monitor Panel", panel)
        self.assertIn("DATABASE", panel)

        await self.send("/cmd")
        commands = self.msg.reply_photo.await_args.kwargs["caption"]
        self.assertIn("/recover env", commands)
        self.assertIn("/logs", commands)

        await self.send("/add @example ACTIVE")
        self.assertEqual(
            self.store.conn.execute(
                "SELECT status FROM monitors WHERE username='example'"
            ).fetchone()[0],
            "ACTIVE",
        )

        await self.send("/remove @example")
        self.assertIsNone(
            self.store.conn.execute(
                "SELECT username FROM monitors WHERE username='example'"
            ).fetchone()
        )

        await self.send("/logs")
        logs = self.msg.reply_photo.await_args.kwargs["caption"]
        self.assertIn("RECENT EVENTS", logs)
        self.assertIn("Database OK", logs)

    async def test_legacy_invalid_url_row_does_not_poison_saves(self):
        cid, created = self.store.save(VALUES)
        self.assertTrue(created)
        # Simulate a legacy v1 row whose URL no longer passes validation.
        self.store.conn.execute(
            "UPDATE cases SET original=? WHERE id=?", ("http://localhost/old", cid)
        )
        self.store.conn.commit()
        other = list(VALUES)
        other[0] = "Other case"
        other[2] = "https://youtube.com/watch?v=xyz"
        other[4] = "https://instagram.com/p/B2/"
        new_id, created2 = self.store.save(other)
        self.assertTrue(created2)
        self.assertNotEqual(new_id, cid)
        # Duplicate detection still works for valid stored rows.
        dupe_id, created3 = self.store.save(other)
        self.assertEqual((dupe_id, created3), (new_id, False))

    async def test_add_url_needs_type_prompts_type_then_review(self):
        # Direct /add with a URL whose type cannot be inferred must prompt
        # for the type (previously raised KeyError on parsed["target_type"]).
        await self.send("/add https://youtube.com/")
        self.assertIn("Select the target type", self.msg.reply_text.await_args.args[0])
        await self.send("wtype:channel", True)
        # Callback panels edit the query message rather than replying anew.
        self.assertIn(
            "Review Scheduled Watch",
            self.u.callback_query.edit_message_text.await_args.args[0],
        )
        draft = self.ctx.user_data["watch_draft"]
        self.assertEqual(draft["parsed"]["target_type"], "channel")
        # Confirming creates the watch instead of erroring. (The wtype
        # handler previously also KeyError'd on draft["platform"] here.)
        await self.send("wconfirm", True)
        self.assertEqual(
            self.store.conn.execute("SELECT count(*) FROM watches").fetchone()[0], 1
        )

    async def test_plain_text_card_navigation_and_escaping(self):
        self.u.effective_user.full_name = "A <b> & B"
        self.store.observe("sample", "UNAVAILABLE")
        for phrase in ("नमस्ते", "hello", "/unknown", "/start"):
            await self.send(phrase)
            photo = self.msg.reply_photo.await_args
            self.assertTrue(photo.args[0].startswith(b"\xff\xd8"))
            self.assertEqual(photo.kwargs["parse_mode"], "HTML")
            self.assertIn("A &lt;b&gt; &amp; B", photo.kwargs["caption"])
            self.assertIn("Down: 1", photo.kwargs["caption"])
            self.assertLessEqual(len(photo.kwargs["caption"]), 1024)
        self.assertEqual(self.msg.reply_photo.await_count, 4)
        self.msg.photo = [object()]
        await self.send("settings", True)
        self.u.callback_query.edit_message_caption.assert_awaited_once()
        for action in ("cmd", "cfg:toggle:add", "home", "extras", "logs", "recover", "home"):
            await self.send(action, True)
            query = self.u.callback_query
            if action == "extras":
                query.edit_message_caption.assert_awaited_once()
            else:
                media = query.edit_message_media.await_args.args[0]
                self.assertEqual(media.parse_mode, "HTML")
                self.assertLessEqual(len(media.caption), 1024)
        self.msg.reply_text.assert_not_awaited()

    async def test_card_fallback_and_form_input(self):
        with patch("northstar_panels.Card.render", side_effect=OSError):
            await self.send("hello")
        self.assertIn("MySocialAgent / SOCIAL MONITOR", self.msg.reply_text.await_args.args[0])
        await self.send("observe", True)
        await self.send("@sample")
        self.assertIn("Unknown: 1", self.msg.reply_photo.await_args.kwargs["caption"])
        await self.send("/newcase")
        await self.send("My case")
        self.assertEqual(self.ctx.user_data["values"], ["My case"])
        await self.send("/cmd")
        await self.send("नमस्ते")
        self.assertNotIn("mode", self.ctx.user_data)
        self.assertIn("Monitor Panel", self.msg.reply_photo.await_args.kwargs["caption"])

    async def test_private_access_and_rejected_callbacks(self):
        self.assertTrue(authorized(self.u, 42))
        for user, chat, kind in [
            (41, 41, "private"),
            (42, -1, "group"),
            (42, -1, "supergroup"),
        ]:
            self.u.effective_user.id = user
            self.u.effective_chat = NS(id=chat, type=kind)
            await self.send("export", True)
            await self.send("/newcase")
            self.msg.reply_document.assert_not_awaited()
            self.msg.reply_text.assert_not_awaited()
            self.assertFalse(self.ctx.user_data)

    async def test_confirm_upload_export_and_cancel(self):
        await self.send("/newcase")
        await self.send("/cancel")
        self.assertNotIn("values", self.ctx.user_data)
        await self.send("/newcase")
        for value in VALUES:
            await self.send(value or "skip", not value)
        self.assertEqual(
            self.store.conn.execute("SELECT count(*) FROM cases").fetchone()[0], 0
        )
        await self.send("confirm", True)
        cid = self.ctx.user_data["cid"]
        await self.send("add", True)
        self.msg.document = NS(file_id="abc", file_name="record.txt", file_size=5)
        self.ctx.bot.get_file.return_value.download_as_bytearray.return_value = b"hello"
        await self.send("")
        await self.send("preview", True)
        self.assertIn(
            "record.txt", self.u.callback_query.edit_message_text.await_args.args[0]
        )
        await self.send("export", True)
        draft = self.msg.reply_document.await_args.args[0].decode()
        for phrase in [
            cid,
            "INCOMPLETE",
            "DRAFT — FOR MANUAL REVIEW ONLY",
            VALUES[7],
            hashlib.sha256(b"hello").hexdigest(),
            "unverified",
            "Manual review checklist",
        ]:
            self.assertIn(phrase, draft)
        self.assertEqual(next(self.store.root.rglob("*.txt")).read_bytes(), b"hello")

    def test_pair_identity_edit_and_restart(self):
        cid, _ = self.store.save(VALUES)
        values = VALUES.copy()
        values[2] = "https://www.youtube.com/watch?v=abc&t=15"
        values[4] = "https://instagram.com/reel/A1"
        self.assertEqual(self.store.save(values), (cid, False))
        values[0] = "Edited"
        self.store.save(values, cid)
        other = Store(self.db, self.store.root)
        try:
            self.assertEqual(other.fields(cid), values)
            self.assertEqual(other.conn.execute("PRAGMA user_version").fetchone()[0], 4)
        finally:
            other.conn.close()
        self.assertNotEqual(normalized(values[2]), normalized(values[2] + "0"))

    def test_invalid_urls_files_and_foreign_database(self):
        cid, _ = self.store.save(VALUES)
        for url in [
            "file:///local",
            "https://user@host.test/x",
            "https://ex ample.org",
        ]:
            with self.assertRaises(ValueError):
                normalized(url)
        for name, data in [
            ("../outside.txt", b"x"),
            ("x.pdf", b"MZ"),
            ("x.png", b"x"),
            ("x.txt", b"x" * (10 * 1024**2 + 1)),
        ]:
            with self.assertRaises(ValueError):
                self.store.attach(cid, name, data)
        other = self.db.with_name("legacy.db")
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE monitors(id INTEGER)")
        conn.close()
        before = other.read_bytes()
        with self.assertRaises(ValueError):
            Store(other, self.store.root)
        self.assertEqual(other.read_bytes(), before)

    async def test_rate_limit(self):
        for _ in range(21):
            await self.send("/menu")
        self.assertEqual(self.msg.reply_photo.await_count, 20)

    def test_bad_config_redacted(self):
        with patch.dict(
            os.environ,
            {"TELEGRAM_BOT_TOKEN": "sensitive-test-value", "TELEGRAM_ADMIN_ID": "0"},
        ):
            with self.assertRaises(ValueError) as failure:
                credentials()
            self.assertNotIn("sensitive", str(failure.exception))

    async def test_unauthorized_upload_no_download_or_mutation(self):
        cid, _ = self.store.save(VALUES)
        self.ctx.user_data.update(cid=cid, mode="add", stamp="known")
        self.msg.document = NS(file_id="private", file_name="record.txt", file_size=5)
        for uid, chat, kind in [(41, 41, "private"), (42, -1, "group")]:
            self.u.effective_user.id = uid
            self.u.effective_chat = NS(id=chat, type=kind)
            before = self.ctx.user_data.copy()
            await self.send("")
            await self.send("export", True)
            self.assertEqual(self.ctx.user_data, before)
            self.ctx.bot.get_file.assert_not_awaited()
            self.msg.reply_document.assert_not_awaited()
        self.assertEqual(
            self.store.conn.execute("SELECT count(*) FROM evidence").fetchone()[0], 0
        )

    async def test_stale_confirm_cancel_and_replay(self):
        await self.send("/newcase")
        for value in VALUES:
            await self.send(value or "skip", not value)
        old_stamp = self.ctx.user_data["stamp"]
        await self.send("/cancel")
        self.u.callback_query = NS(
            data=old_stamp + "|confirm",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        await self.ui.handle(self.u, self.ctx)
        self.assertEqual(
            self.store.conn.execute("SELECT count(*) FROM cases").fetchone()[0], 0
        )
        self.ui.recent.clear()
        await self.send("/newcase")
        for value in VALUES:
            await self.send(value or "skip", not value)
        await self.send("confirm", True)
        replay = self.u.callback_query
        await self.ui.handle(self.u, self.ctx)
        self.assertEqual(
            self.store.conn.execute("SELECT count(*) FROM cases").fetchone()[0], 1
        )
        self.assertEqual(replay.edit_message_text.await_count, 1)

    def test_url_variants_preserve_source_offsets(self):
        cid, _ = self.store.save(VALUES)
        for url in [
            "https://youtube.com/shorts/abc?t=30",
            "https://youtube.com/embed/abc?start=10",
            "https://youtube.com/watch?t=999&v=abc",
            "https://youtu.be/abc#t=20",
        ]:
            values = VALUES.copy()
            values[2] = url
            values[4] = "https://instagram.com/p/A1/?img_index=2"
            self.assertEqual(self.store.save(values), (cid, False))
        self.assertEqual(self.store.fields(cid), VALUES)
        self.assertIn("t=15", normalized(VALUES[2]))
        self.assertIn("#t=20", normalized("https://youtu.be/abc#t=20"))
        self.assertNotEqual(identity(VALUES[2]), identity("https://youtu.be/xyz"))

    async def test_preview_export_exact_snapshot_and_invalidation(self):
        cid, _ = self.store.save(VALUES)
        self.ctx.user_data.update(cid=cid, stamp="ready")
        await self.send("preview", True)
        preview = self.ctx.user_data["draft"]
        with patch.object(
            self.store, "draft", side_effect=AssertionError("must reuse preview")
        ):
            await self.send("export", True)
        self.assertEqual(self.msg.reply_document.await_args.args[0], preview.encode())
        await self.send("add", True)
        await self.send("new supporting note")
        await self.send("export", True)
        self.assertIn("note.txt", self.msg.reply_document.await_args.args[0].decode())

    async def test_upload_size_mismatch_and_binary_restart(self):
        cid, _ = self.store.save(VALUES)
        self.ctx.user_data.update(cid=cid, stamp="ready")
        await self.send("add", True)
        self.msg.document = NS(file_id="a", file_name="record.txt", file_size=6)
        self.ctx.bot.get_file.return_value.download_as_bytearray.return_value = b"hello"
        await self.send("")
        self.assertEqual(
            self.store.conn.execute("SELECT count(*) FROM evidence").fetchone()[0], 0
        )
        data = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
        self.store.attach(cid, "original.png", data)
        self.store.conn.close()
        self.store = Store(self.db, self.store.root)
        row = self.store.conn.execute(
            "SELECT path,bytes,sha256 FROM evidence"
        ).fetchone()
        self.assertEqual((self.store.root / cid / row[0]).read_bytes(), data)
        self.assertEqual(row[1:], (len(data), hashlib.sha256(data).hexdigest()))

    def test_backup_restore_and_failed_attachment_rollback(self):
        cid, _ = self.store.save(VALUES)
        self.store.conn.execute(
            "CREATE TRIGGER reject_evidence BEFORE INSERT ON evidence BEGIN SELECT RAISE(ABORT, 'test'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.attach(cid, "note.txt", b"evidence")
        self.assertEqual(list(self.store.root.rglob("*.txt")), [])
        backup = self.db.with_name("backup.db")
        with closing(sqlite3.connect(backup)) as target:
            self.store.conn.backup(target)
            self.assertEqual(
                target.execute("PRAGMA integrity_check").fetchone()[0], "ok"
            )
        restored = Store(backup, self.store.root)
        try:
            self.assertEqual(restored.fields(cid), VALUES)
        finally:
            restored.conn.close()

    def test_version_one_migration_and_manual_observations(self):
        legacy = self.db.with_name("version1.db")
        c = sqlite3.connect(legacy)
        c.executescript("""CREATE TABLE cases(id TEXT PRIMARY KEY, original TEXT, copy TEXT, fields TEXT, created TEXT, UNIQUE(original,copy));
            CREATE TABLE evidence(id TEXT PRIMARY KEY, cid TEXT REFERENCES cases(id), name TEXT, received TEXT, bytes INTEGER, sha256 TEXT, path TEXT);
            PRAGMA application_id=1163282756; PRAGMA user_version=1;""")
        c.close()
        upgraded = Store(legacy, self.store.root)
        try:
            cid, _ = upgraded.save(VALUES)
            upgraded.set_status(cid, "Ready for review")
            upgraded.observe("@Example", "UNKNOWN")
            upgraded.observe("example", "ACTIVE")
            cases, attachments, monitors = upgraded.dashboard()
            self.assertEqual(cases, [("Ready for review", 1)])
            self.assertEqual(attachments, 0)
            self.assertEqual(monitors[0][0:2], ("example", "ACTIVE"))
            self.assertEqual(
                upgraded.conn.execute("SELECT count(*) FROM monitor_events").fetchone()[
                    0
                ],
                2,
            )
            self.assertEqual(
                upgraded.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok"
            )
        finally:
            upgraded.conn.close()

    async def test_csv_json_exports_and_manual_ui(self):
        import csv
        import io
        import json

        fields = VALUES.copy()
        fields[0] = "=danger"
        cid, _ = self.store.save(fields)
        self.ctx.user_data.update(cid=cid, stamp="ready")
        await self.send("exportcsv", True)
        rows = list(
            csv.reader(
                io.StringIO(
                    self.msg.reply_document.await_args.args[0].decode("utf-8-sig")
                )
            )
        )
        self.assertEqual(rows[1][1], "'=danger")
        await self.send("exportjson", True)
        self.assertEqual(
            json.loads(self.msg.reply_document.await_args.args[0])["fields_unverified"][
                "Case title"
            ],
            "=danger",
        )
        await self.send("observe", True)
        await self.send("@sample UNKNOWN")
        self.assertEqual(
            self.store.conn.execute("SELECT status FROM monitors").fetchone()[0],
            "UNKNOWN",
        )

    async def test_search_delete_confirmation_and_evidence_retention(self):
        cid, _ = self.store.save(VALUES)
        self.store.attach(cid, "proof.txt", b"real evidence")
        path = next(self.store.root.rglob("*.txt"))
        await self.send("/menu")
        await self.send("search", True)
        await self.send("Test case")
        await self.send("pick:" + cid, True)
        await self.send("delete", True)
        stale = self.ctx.user_data["stamp"]
        await self.send("open", True)
        self.u.callback_query = NS(
            data=stale + "|deleteconfirm",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        await self.ui.handle(self.u, self.ctx)
        self.assertEqual(self.store.fields(cid), VALUES)
        await self.send("delete", True)
        await self.send("deleteconfirm", True)
        with self.assertRaises(ValueError):
            self.store.fields(cid)
        self.assertEqual(path.read_bytes(), b"real evidence")

    async def test_zip_contains_exact_evidence_and_rejects_tampering(self):
        import io
        import json
        import zipfile

        cid, _ = self.store.save(VALUES)
        original = b"important evidence"
        self.store.attach(cid, "proof.txt", original)
        self.ctx.user_data.update(cid=cid, stamp="ready")
        await self.send("exportzip", True)
        with zipfile.ZipFile(
            io.BytesIO(self.msg.reply_document.await_args.args[0])
        ) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            entry = manifest["attachments"][0]
            self.assertEqual(archive.read(entry["file"]), original)
            self.assertEqual(entry["sha256"], hashlib.sha256(original).hexdigest())
            self.assertIn(b"FOR MANUAL REVIEW ONLY", archive.read("draft.txt"))
        next(self.store.root.rglob("*.txt")).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.store.package(cid, "draft")

    async def test_pdf_export_uses_preview_snapshot(self):
        from unittest.mock import patch

        cid, _ = self.store.save(VALUES)
        self.ctx.user_data.update(cid=cid, stamp="ready")
        await self.send("preview", True)
        preview = self.ctx.user_data["draft"]
        await self.send("exportpdf", True)
        self.assertTrue(self.msg.reply_document.await_args.args[0].startswith(b"%PDF-"))
        with patch("telegram_evidence.pdf_draft", return_value=b"pdf") as renderer:
            await self.send("exportpdf", True)
        renderer.assert_called_once_with(preview)

    async def test_home_buttons_route_and_backup_is_valid(self):
        from telegram_evidence import HOME

        cid, _ = self.store.save(VALUES)
        for _, action in HOME:
            self.ui.recent.clear()
            await self.send("/menu")
            markup = self.msg.reply_photo.await_args.kwargs["reply_markup"]
            self.assertEqual(
                [len(row) for row in markup.inline_keyboard], [2, 2, 2, 2, 2, 2]
            )
            await self.send(action, True)
            q = self.u.callback_query
            self.assertEqual(q.edit_message_text.await_count + q.edit_message_media.await_count, 1, action)
        await self.send("settings", True)
        await self.send("backupdb", True)
        data = self.msg.reply_document.await_args.args[0]
        copy = sqlite3.connect(":memory:")
        try:
            copy.deserialize(data)
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(copy.execute("SELECT id FROM cases").fetchone()[0], cid)
        finally:
            copy.close()

    async def test_remove_manual_account_keeps_history(self):
        self.store.observe("sample", "ACTIVE")
        await self.send("/menu")
        await self.send("monitor", True)
        await self.send("remove_monitor", True)
        await self.send("@sample")
        self.assertEqual(
            self.store.conn.execute("SELECT count(*) FROM monitors").fetchone()[0], 0
        )
        self.assertEqual(
            self.store.conn.execute("SELECT count(*) FROM monitor_events").fetchone()[
                0
            ],
            1,
        )

    async def test_meta_workflow_resume_edit_skip_evidence_and_export(self):
        await self.send("/meta")
        await self.send("mnew", True)
        cid = self.ctx.user_data["meta_cid"]
        await self.send("madd", True)
        await self.send("Exact Meta label")
        await self.send("mrequired", True)
        await self.send("4")
        await self.send("madd", True)
        await self.send("Optional field")
        await self.send("moptional", True)
        await self.send("mlimitnone", True)
        await self.send("manswers", True)
        await self.send("12345")
        self.assertEqual(self.ui.meta.fields(cid)[0][4], None)
        await self.send("1234")
        await self.send("mskip", True)
        self.ui.recent.clear()
        await self.send("medit", True)
        await self.send("medit:0", True)
        await self.send("mback", True)
        await self.send("medit", True)
        await self.send("medit:0", True)
        await self.send("ABCD")
        await self.send("mskip", True)
        await self.send("mattach", True)
        self.msg.document = NS(file_id="m", file_name="proof.txt", file_size=5)
        self.ctx.bot.get_file.return_value.download_as_bytearray.return_value = b"proof"
        await self.send("")
        self.msg.document = None
        await self.send("madd", True)
        await self.send("Unfinished label")
        await self.send("/cancel")
        self.store.conn.close()
        self.store = Store(self.db, self.store.root)
        self.ui = Interface(self.store, 42, UTC)
        self.ctx.user_data = {}
        await self.send("/meta")
        await self.send("mopen:" + cid, True)
        self.assertEqual(self.ui.meta.state(cid)["label"], "Unfinished label")
        await self.send("mback", True)
        await self.send("mback", True)
        await self.send("mpreview", True)
        markup = self.u.callback_query.edit_message_text.await_args.kwargs[
            "reply_markup"
        ]
        self.assertTrue(
            any(
                button.url == "https://help.meta.com/requests/1523801815366035/"
                for row in markup.inline_keyboard
                for button in row
            )
        )
        await self.send("mexport", True)
        output = self.msg.reply_document.await_args.args[0].decode()
        self.assertIn("Exact Meta label\nABCD", output)
        self.assertIn("Optional field\n[not provided]", output)
        self.assertIn(hashlib.sha256(b"proof").hexdigest(), output)
        self.assertEqual(next(self.store.root.rglob("*.txt")).read_bytes(), b"proof")

    async def test_meta_permissions_missing_and_cancel(self):
        cid = self.ui.meta.create()
        self.ui.meta.add_field(cid, "Required label", True, 3)
        self.assertIn("Required label\n[MISSING REQUIRED]", self.ui.meta.render(cid))
        with self.assertRaises(ValueError):
            self.ui.meta.answer(cid, 0, "")
        with self.assertRaises(ValueError):
            self.ui.meta.answer(cid, 0, "long")
        self.ctx.user_data.update(meta_cid=cid, stamp="valid")
        self.u.effective_user.id = 41
        self.u.effective_chat.id = 41
        self.msg.document = NS(file_id="x", file_name="x.txt", file_size=1)
        await self.send("mexport", True)
        await self.send("")
        self.msg.reply_document.assert_not_awaited()
        self.ctx.bot.get_file.assert_not_awaited()
        self.assertEqual(self.ui.meta.fields(cid)[0][4], None)
        self.u.effective_user.id = 42
        self.u.effective_chat = NS(id=-1, type="group")
        await self.send("mexport", True)
        self.msg.reply_document.assert_not_awaited()

    async def test_meta_edit_field_validation_and_stale_callback(self):
        await self.send("/meta")
        await self.send("mnew", True)
        cid = self.ctx.user_data["meta_cid"]
        self.ui.meta.add_field(cid, "Old label", False, None)
        self.ui.meta.answer(cid, 0, "original")
        await self.send("mfieldedit", True)
        await self.send("mfield:0", True)
        await self.send("Exact edited label")
        await self.send("mrequired", True)
        await self.send("3")
        self.assertEqual(self.ui.meta.fields(cid)[0][1], "Old label")
        await self.send("20")
        self.assertEqual(
            self.ui.meta.fields(cid)[0][1:], ("Exact edited label", 1, 20, "original")
        )
        await self.send("madd", True)
        old = self.ctx.user_data["stamp"]
        await self.send("/cancel")
        self.u.callback_query = NS(
            data=old + "|mrequired", answer=AsyncMock(), edit_message_text=AsyncMock()
        )
        await self.ui.handle(self.u, self.ctx)
        self.assertEqual(len(self.ui.meta.fields(cid)), 1)
        with self.assertRaises(ValueError):
            self.ui.meta.add_field(cid, "Password", True, None)
        with self.assertRaises(ValueError):
            self.ui.meta.add_field(cid, "OTP", True, None)

    async def test_official_instagram_snapshots_backoff_and_restart(self):
        import httpx

        from instagram_monitor import InstagramMonitor

        responses = [
            httpx.Response(
                200,
                json={
                    "id": "123",
                    "username": "owner",
                    "followers_count": 10,
                    "follows_count": 2,
                    "media_count": 3,
                    "biography": "hello",
                },
            ),
            httpx.Response(
                200,
                json={
                    "id": "123",
                    "username": "owner",
                    "followers_count": 12,
                    "follows_count": 2,
                    "media_count": 3,
                    "biography": "hello",
                },
            ),
            httpx.Response(429, json={"error": "rate limited"}),
        ]

        def handler(request):
            self.assertEqual(request.url.host, "graph.instagram.com")
            self.assertNotIn("test-token", str(request.url))
            self.assertEqual(request.headers["authorization"], "Bearer test-token")
            return responses.pop(0)

        api = InstagramMonitor(
            self.store, "test-token", True, 900, transport=httpx.MockTransport(handler)
        )
        result, payload = await api.check()
        self.assertEqual(result, "OK")
        self.assertEqual(payload[1], [])
        self.assertEqual((await api.check())[0], "waiting")
        self.store.conn.execute("UPDATE instagram_check_state SET next_due=NULL")
        self.store.conn.commit()
        result, payload = await api.check()
        self.assertEqual(payload[1], ["Followers: 10 → 12"])
        self.store.conn.execute("UPDATE instagram_check_state SET next_due=NULL")
        self.store.conn.commit()
        self.assertEqual((await api.check())[0], "UNKNOWN")
        self.assertEqual((await api.check())[0], "waiting")
        self.assertEqual(
            self.store.conn.execute(
                "SELECT count(*) FROM instagram_snapshots"
            ).fetchone()[0],
            2,
        )
        self.store.conn.close()
        self.store = Store(self.db, self.store.root)
        self.assertEqual(
            self.store.conn.execute(
                "SELECT last_result FROM instagram_check_state"
            ).fetchone()[0],
            "UNKNOWN",
        )
        self.assertEqual(
            self.store.conn.execute(
                "SELECT followers FROM instagram_snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()[0],
            12,
        )

    async def test_facebook_login_pins_instagram_account(self):
        import httpx
        from instagram_monitor import InstagramMonitor

        def respond(request):
            self.assertEqual(request.url.host, "graph.facebook.com")
            self.assertEqual(request.url.path, "/v24.0/1234")
            self.assertEqual(request.headers["authorization"], "Bearer sample-token")
            self.assertNotIn("sample-token", str(request.url))
            return httpx.Response(200, json={"id": "1234", "username": "demo"})

        with patch.dict(os.environ, {
            "INSTAGRAM_MONITOR_ENABLED": "true", "INSTAGRAM_FACEBOOK_IG_ID": "1234",
            "INSTAGRAM_API_VERSION": "v24.0", "INSTAGRAM_ACCESS_TOKEN": "sample-token",
        }):
            self.ui.instagram = InstagramMonitor.from_env(self.store)
        self.ui.instagram.transport = httpx.MockTransport(respond)
        self.assertEqual((await self.ui.instagram.check())[0], "OK")
        await self.send("/status")
        self.assertIn("Instagram: OK", self.msg.reply_text.await_args.args[0])

    async def test_wrong_instagram_account_is_not_saved(self):
        import httpx
        from instagram_monitor import InstagramMonitor

        with self.assertRaises(ValueError):
            InstagramMonitor(self.store, facebook_ig_id="../me")
        api = InstagramMonitor(
            self.store, "sample", True, facebook_ig_id="1234",
            transport=httpx.MockTransport(lambda request: httpx.Response(
                200, json={"id": "5678", "username": "other"}
            )),
        )
        self.assertEqual((await api.check())[0], "UNKNOWN")
        self.assertEqual(self.store.conn.execute("SELECT count(*) FROM instagram_snapshots").fetchone()[0], 0)

    async def test_instagram_disabled_and_unauthorized_controls(self):
        from instagram_monitor import InstagramMonitor

        api = InstagramMonitor(self.store)
        self.assertEqual((await api.check())[0], "disabled")
        self.ctx.user_data["stamp"] = "valid"
        self.u.effective_user.id = 41
        self.u.effective_chat.id = 41
        await self.send("igcheck", True)
        self.assertIsNone(
            self.store.conn.execute(
                "SELECT last_checked FROM instagram_check_state"
            ).fetchone()[0]
        )
        self.msg.reply_text.assert_not_awaited()

    async def test_instagram_background_sends_only_real_changes_to_admin(self):
        import asyncio

        import httpx

        from instagram_monitor import InstagramMonitor

        received = asyncio.Event()
        bot = NS(send_message=AsyncMock(side_effect=lambda **kwargs: received.set()))
        responses = [
            httpx.Response(
                200, json={"id": "1", "username": "mine", "followers_count": 1}
            ),
            httpx.Response(
                200, json={"id": "1", "username": "mine", "followers_count": 2}
            ),
        ]
        api = InstagramMonitor(
            self.store,
            "dummy",
            True,
            900,
            transport=httpx.MockTransport(lambda request: responses.pop(0)),
        )
        await api.check()
        self.store.conn.execute("UPDATE instagram_check_state SET next_due=NULL")
        self.store.conn.commit()
        task = asyncio.create_task(api.run(bot, 42))
        try:
            await asyncio.wait_for(received.wait(), 3)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(bot.send_message.await_args.kwargs["chat_id"], 42)
        self.assertIn("Followers: 1 → 2", bot.send_message.await_args.kwargs["text"])

    def test_v3_migration_preserves_cases_meta_and_manual_history(self):
        cid, _ = self.store.save(VALUES)
        meta_id = self.ui.meta.create()
        self.ui.meta.add_field(meta_id, "Exact label", True, 50)
        self.ui.meta.answer(meta_id, 0, "existing")
        self.store.observe("account", "UNKNOWN")
        self.store.conn.executescript(
            "DROP TABLE instagram_snapshots; DROP TABLE instagram_check_state; PRAGMA user_version=3;"
        )
        self.store.conn.close()
        self.store = Store(self.db, self.store.root)
        self.assertEqual(self.store.fields(cid), VALUES)
        self.assertEqual(
            self.store.conn.execute(
                "SELECT answer FROM meta_fields WHERE cid=?", (meta_id,)
            ).fetchone()[0],
            "existing",
        )
        self.assertEqual(
            self.store.conn.execute(
                "SELECT status FROM monitors WHERE username='account'"
            ).fetchone()[0],
            "UNKNOWN",
        )
        self.assertEqual(
            self.store.conn.execute("PRAGMA user_version").fetchone()[0], 4
        )
        self.assertEqual(
            self.store.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok"
        )

    async def test_public_users_separate_cases_files_backup_and_owner_features(self):
        from telegram_evidence import PublicRouter

        router = PublicRouter(self.ui, Path(self.tmp.name) / "users", UTC)
        try:
            admin_cid, _ = self.store.save(VALUES)
            self.store.attach(admin_cid, "secret.txt", b"admin-secret")
            admin_meta = self.ui.meta.create()
            self.ui.meta.add_field(admin_meta, "Private field", True, None)
            self.ui.meta.answer(admin_meta, 0, "private answer")
            self.u.effective_user.id = 43
            self.u.effective_chat.id = 43
            self.msg.text = "/start group"
            await router.handle(self.u, self.ctx)
            self.assertIn("PRIVATE USER", self.msg.reply_photo.await_args.kwargs["caption"])
            new_ui = router.user_interface(43)
            self.assertEqual(
                new_ui.store.conn.execute("SELECT count(*) FROM cases").fetchone()[0], 0
            )
            self.assertFalse(new_ui.instagram.enabled)
            self.assertFalse(new_ui.allow_meta)
            new_cid, created = new_ui.store.save(VALUES)
            self.assertTrue(created)
            self.assertNotEqual(new_cid, admin_cid)
            with self.assertRaises(ValueError):
                new_ui.store.fields(admin_cid)
            with self.assertRaises(ValueError):
                new_ui.meta.state(admin_meta)
            self.assertEqual(list(new_ui.store.root.rglob("*.txt")), [])
            self.ctx.user_data["stamp"] = "x"
            self.u.callback_query = NS(
                data="x|pick:" + admin_cid,
                answer=AsyncMock(),
                edit_message_text=AsyncMock(),
            )
            await router.handle(self.u, self.ctx)
            self.assertIn("Invalid input", self.msg.reply_text.await_args.args[0])
            self.ctx.user_data["stamp"] = "y"
            self.u.callback_query = NS(
                data="y|backupdb", answer=AsyncMock(), edit_message_text=AsyncMock()
            )
            await router.handle(self.u, self.ctx)
            backup = sqlite3.connect(":memory:")
            try:
                backup.deserialize(self.msg.reply_document.await_args.args[0])
                self.assertEqual(
                    backup.execute("SELECT id FROM cases").fetchone()[0], new_cid
                )
                self.assertEqual(
                    backup.execute("SELECT count(*) FROM meta_fields").fetchone()[0], 0
                )
            finally:
                backup.close()
            router.close()
            self.assertEqual(router.user_interface(43).store.fields(new_cid), VALUES)
            self.assertEqual(self.store.fields(admin_cid), VALUES)
        finally:
            router.close()

    async def test_public_group_command_only_offers_private_chat(self):
        from telegram_evidence import PublicRouter

        router = PublicRouter(self.ui, Path(self.tmp.name) / "users", UTC)
        try:
            self.u.effective_user.id = 43
            self.u.effective_chat = NS(id=-123, type="supergroup")
            self.ctx.bot = NS(username="ExampleCaseBot", get_file=AsyncMock())
            self.msg.text = "/start@ExampleCaseBot"
            await router.handle(self.u, self.ctx)
            button = self.msg.reply_text.await_args.kwargs[
                "reply_markup"
            ].inline_keyboard[0][0]
            self.assertEqual(button.url, "https://t.me/ExampleCaseBot?start=group")
            self.assertEqual(len(router.users), 0)
            self.msg.reply_text.reset_mock()
            self.msg.text = None
            self.msg.document = NS(file_id="f", file_name="secret.txt", file_size=1)
            await router.handle(self.u, self.ctx)
            self.ctx.bot.get_file.assert_not_awaited()
            self.msg.reply_text.assert_not_awaited()
            self.assertEqual(len(router.users), 0)
        finally:
            router.close()
