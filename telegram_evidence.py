"""Private long-polling interface for the Phase 1 evidence tracker."""

import argparse
import asyncio
import csv
import io
import json
import logging
import os
import re
import sqlite3
import time
from collections import OrderedDict, deque
from pathlib import Path
from uuid import uuid4
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, TypeHandler

from evidence_store import FIELDS, LIMIT, OPTIONAL, Store, normalized, validate
from instagram_monitor import InstagramMonitor
from meta_workflow import MetaWorkflow

HOME = [
    ("➕ New case", "new"),
    ("📎 Add evidence", "list:add"),
    ("📝 Preview draft", "list:preview"),
    ("📤 Export", "list:export"),
    ("📁 My cases", "list"),
    ("📡 Monitoring", "monitor"),
    ("📊 Dashboard", "dashboard"),
    ("⚙️ Settings", "settings"),
    ("📋 Open Meta Case", "meta"),
    ("❔ Help & instructions", "help"),
]
NAV = [("❌ Cancel / Home", "home")]


def authorized(update, admin):
    chat, user = update.effective_chat, update.effective_user
    return bool(
        user and chat and chat.type == "private" and chat.id == user.id == admin
    )


def credentials():
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    admin = os.getenv("TELEGRAM_ADMIN_ID", "")
    if not re.fullmatch(r"[1-9]\d*:[A-Za-z0-9_-]{20,}", token) or not re.fullmatch(
        r"[1-9]\d*", admin
    ):
        raise ValueError("Set a valid bot token and numeric admin ID in .env.telegram.")
    return token, int(admin)


def pdf_draft(draft):
    """Render the same factual snapshot used in TXT, using a local Unicode font."""
    candidates = (
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    )
    font = next((path for path in candidates if path.is_file()), None)
    if font is None:
        raise ValueError("No Unicode font available for PDF export")
    pdfmetrics.registerFont(TTFont("EvidenceDraft", str(font)))
    output = io.BytesIO()
    style = ParagraphStyle(
        "evidence",
        fontName="EvidenceDraft",
        fontSize=9,
        leading=13,
        splitLongWords=True,
    )
    doc = SimpleDocTemplate(output, title="Evidence draft — manual review only")
    doc.build(
        [
            item
            for line in draft.splitlines()
            for item in (Paragraph(escape(line) or "&nbsp;", style), Spacer(1, 3))
        ]
    )
    return output.getvalue()


class Interface:
    def __init__(
        self, store, admin, zone, *, allow_linked_instagram=True, allow_meta=True
    ):
        self.store, self.admin, self.zone = store, admin, zone
        self.meta = MetaWorkflow(store)
        self.instagram = (
            InstagramMonitor.from_env(store)
            if allow_linked_instagram
            else InstagramMonitor(store)
        )
        self.allow_linked_instagram = allow_linked_instagram
        self.allow_meta = allow_meta
        self.home = (
            HOME if allow_meta else [button for button in HOME if button[1] != "meta"]
        )
        self.recent = deque()
        self.started = time.monotonic()

    async def error(self, update, ctx):
        # Never log exception text: transport errors may embed credential URLs.
        print("Telegram operation failed; retry from /menu. No error details logged.")

    async def handle(self, update, ctx):
        if not authorized(update, self.admin):
            return
        t = time.monotonic()
        while self.recent and self.recent[0] <= t - 10:
            self.recent.popleft()
        if len(self.recent) >= 20:
            return
        self.recent.append(t)
        state = ctx.user_data
        q = update.callback_query
        msg = update.effective_message
        if not msg:
            return
        action = ""
        value = (msg.text or "").strip() if not q else ""
        if q:
            await q.answer()
            stamp, _, action = (q.data or "").partition("|")
            if stamp != state.get("stamp"):
                return
        elif value.startswith("/"):
            command = value.split(maxsplit=1)[0].partition("@")[0]
            action = {
                "/start": "home",
                "/menu": "home",
                "/newcase": "new",
                "/cases": "list",
                "/export": "list:export",
                "/help": "help",
                "/cancel": "home",
                "/monitor": "monitor",
                "/status": "monitor",
                "/history": "monitorhistory",
                "/settings": "settings",
                "/meta": "meta",
            }.get(command, "help")

        async def show(body, buttons):
            stamp = uuid4().hex[:8]
            state["stamp"] = stamp
            items = [
                InlineKeyboardButton(label, url=code[4:])
                if code.startswith("url:")
                else InlineKeyboardButton(label, callback_data=stamp + "|" + code)
                for label, code in buttons
            ]
            markup = InlineKeyboardMarkup(
                (
                    [
                        items[i : min(i + 2, len(items) - 1)]
                        for i in range(0, len(items) - 1, 2)
                    ]
                    + [items[-1:]]
                )
                if buttons is self.home
                else [[item] for item in items]
            )
            if q:
                await q.edit_message_text(
                    body, reply_markup=markup, disable_web_page_preview=True
                )
            else:
                await msg.reply_text(
                    body, reply_markup=markup, disable_web_page_preview=True
                )

        def detail():
            return [
                ("Add evidence", "add"),
                ("Preview draft", "preview"),
                ("Export TXT", "export"),
                ("Export JSON", "exportjson"),
                ("Export CSV", "exportcsv"),
                ("Export PDF", "exportpdf"),
                ("Export ZIP", "exportzip"),
                ("Change status", "statuses"),
                ("Edit details", "edit"),
                ("Delete case record", "delete"),
                ("My cases", "list"),
                ("Search cases", "search"),
                ("Home", "home"),
            ]

        try:
            meta_value = (msg.text or "") if not q else ""
            if not self.allow_meta and (
                action == "meta"
                or (
                    action.startswith("m")
                    and action not in ("monitor", "monitorhistory")
                )
            ):
                await show(
                    "This owner's Meta request workflow is private and is not available to other users.",
                    self.home,
                )
                return
            if self.allow_meta and await self.meta.handle(
                action, meta_value, msg, ctx, state, show
            ):
                return
            if action in ("home", "help"):
                state.clear()
                cases, attachments, monitors = self.store.dashboard()
                first_name = (
                    getattr(update.effective_user, "first_name", None) or "there"
                ).replace("\n", " ")[:80]
                home = (
                    f"🛡 INSTA MONITOR\nPrivate evidence & account observations\n\n"
                    f"Welcome, {first_name}\n\n📁 Cases: {sum(count for _, count in cases)}\n"
                    f"📎 Evidence: {attachments}\n📡 Observed accounts: {len(monitors)}\n"
                    "🟢 Database: connected\n\nSelect an action to continue."
                )
                await show(
                    home
                    if action == "home"
                    else "Create a case, confirm its details, then add evidence. Use /cancel to discard an unfinished form.",
                    self.home,
                )
            elif action == "dashboard":
                cases, attachments, monitors = self.store.dashboard()
                lines = [
                    "Dashboard",
                    f"Cases: {sum(count for _, count in cases)}",
                    *(f"{status}: {count}" for status, count in cases),
                    f"Attachments: {attachments}",
                    f"Watched accounts: {len(monitors)}",
                    f"Uptime: {int(time.monotonic() - self.started)} seconds",
                    "Database: "
                    + (
                        "OK"
                        if self.store.conn.execute("PRAGMA quick_check").fetchone()[0]
                        == "ok"
                        else "ERROR"
                    ),
                    *(
                        f"@{name}: {status} (manual, {date})"
                        for name, status, date in monitors[:20]
                    ),
                ]
                await show("\n".join(lines), self.home)
            elif action == "settings":
                await show(
                    f"Settings and security\nTimezone: {self.zone}\nAccess: private chat with separate user storage\nTelegram bot chats are not end-to-end encrypted.\nMonitoring: manual observations and optional owner-only linked-account API.\nNotification controls, quiet hours and language settings are not available yet.",
                    [("Download database backup", "backupdb"), ("Home", "home")],
                )
            elif action == "backupdb":
                backup = sqlite3.connect(":memory:")
                try:
                    self.store.conn.backup(backup)
                    if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError("Backup integrity failure")
                    data = backup.serialize()
                finally:
                    backup.close()
                await msg.reply_document(data, filename="evidence-database-backup.db")
                await show(
                    "Database backup delivered. Evidence files are not included; back up the evidence folder separately.",
                    [("Settings", "settings"), ("Home", "home")],
                )
            elif action in ("monitor", "monitorhistory"):
                rows = self.store.conn.execute(
                    "SELECT username,status,observed FROM "
                    + (
                        "monitor_events ORDER BY id DESC"
                        if action == "monitorhistory"
                        else "monitors ORDER BY username"
                    )
                    + " LIMIT 20"
                ).fetchall()
                lines = [
                    "Manual observations (not platform verdicts):",
                    *(f"@{name}: {status} — {date}" for name, status, date in rows),
                ]
                await show(
                    "\n".join(lines),
                    [
                        *(
                            [("Linked professional account", "igsummary")]
                            if self.allow_linked_instagram
                            else []
                        ),
                        ("Record observation", "observe"),
                        ("Remove watched account", "remove_monitor"),
                        ("History", "monitorhistory"),
                        ("Home", "home"),
                    ],
                )
            elif action == "igsummary" and self.allow_linked_instagram:
                await show(
                    self.instagram.summary(),
                    [
                        ("Check linked account", "igcheck"),
                        ("Snapshot history", "ighistory"),
                        ("Back", "monitor"),
                        ("Home", "home"),
                    ],
                )
            elif action == "igcheck" and self.allow_linked_instagram:
                result, _ = await self.instagram.check()
                descriptions = {
                    "disabled": "Not configured or disabled.",
                    "waiting": "A check is not due yet; the minimum interval or backoff still applies.",
                    "UNKNOWN": "API check failed; status is UNKNOWN. No conclusion about account availability.",
                    "OK": "API snapshot saved.",
                }
                await show(
                    descriptions[result] + "\n\n" + self.instagram.summary(),
                    [
                        ("Snapshot history", "ighistory"),
                        ("Back", "igsummary"),
                        ("Home", "home"),
                    ],
                )
            elif action == "ighistory" and self.allow_linked_instagram:
                rows = self.store.conn.execute(
                    "SELECT observed,username,followers,following,posts FROM instagram_snapshots ORDER BY id DESC LIMIT 15"
                ).fetchall()
                lines = ["Linked account snapshot history (UTC):"] + [
                    f"{date} · @{name} · followers {followers if followers is not None else '?'} · following {following if following is not None else '?'} · posts {posts if posts is not None else '?'}"
                    for date, name, followers, following, posts in rows
                ]
                await show("\n".join(lines), [("Back", "igsummary"), ("Home", "home")])
            elif action == "search":
                state.clear()
                state["mode"] = "search"
                await show("Send a case title, ID, URL or other search text.", NAV)
            elif action == "remove_monitor":
                state.clear()
                state["mode"] = "remove_monitor"
                await show(
                    "Send the username to remove from the watchlist. Observation history is retained.",
                    NAV,
                )
            elif action == "observe":
                state.clear()
                state["mode"] = "observe"
                await show(
                    "Send @username and status separated by a space: ACTIVE, UNAVAILABLE or UNKNOWN. This records your own observation; it does not check Instagram.",
                    NAV,
                )
            elif action in ("new", "edit"):
                cid = state.get("cid") if action == "edit" else None
                state.clear()
                state.update(mode="form", values=[], cid=cid)
                await show(
                    "Step 1/10 · "
                    + FIELDS[0]
                    + (" (replace case details)" if cid else ""),
                    NAV,
                )
            elif action.startswith(("list", "page:")):
                offset = int(action.split(":")[1]) if action.startswith("page:") else 0
                target = (
                    state.get("target", "open")
                    if offset or action.startswith("page:")
                    else (action.partition(":")[2] or "open")
                )
                state.clear()
                state["target"] = target
                rows = self.store.conn.execute(
                    "SELECT id FROM cases ORDER BY rowid DESC LIMIT 9 OFFSET ?",
                    (offset,),
                ).fetchall()
                buttons = [
                    (self.store.fields(cid)[0][:50], "pick:" + cid)
                    for (cid,) in rows[:8]
                ]
                if offset:
                    buttons.append(("Previous", f"page:{offset - 8}"))
                if len(rows) > 8:
                    buttons.append(("Next", f"page:{offset + 8}"))
                await show(
                    "Select a case" if rows else "No cases yet.",
                    buttons + [("Search cases", "search"), ("Home", "home")],
                )
            else:
                if action.startswith("pick:"):
                    state["cid"] = action[5:]
                    action = state.get("target", "open")
                cid = state.get("cid")
                if action == "open":
                    await show(self.store.fields(cid)[0], detail())
                elif action == "delete":
                    self.store.fields(cid)
                    state["mode"] = "delete"
                    await show(
                        "Delete this case record and its database receipts? This cannot be undone. Original evidence files remain on disk and will no longer appear in the bot.",
                        [("Confirm deletion", "deleteconfirm"), ("Cancel", "open")],
                    )
                elif action == "deleteconfirm" and state.get("mode") == "delete":
                    self.store.delete_record(cid)
                    state.clear()
                    await show(
                        "Case record deleted; evidence files remain on disk.", self.home
                    )
                elif action in ("exportzip", "exportpdf"):
                    if state.get("draft_cid") != cid:
                        state["draft"] = self.store.draft(cid, self.zone)
                        state["draft_cid"] = cid
                    if action == "exportzip":
                        data = self.store.package(cid, state["draft"])
                        ext, message = (
                            "zip",
                            "ZIP delivered; file hashes were checked before packaging.",
                        )
                    else:
                        data = pdf_draft(state["draft"])
                        ext, message = (
                            "pdf",
                            "PDF delivered; review the rendering before use.",
                        )
                    await msg.reply_document(data, filename=f"case-{cid}.{ext}")
                    await show(message, detail())
                elif action == "statuses":
                    await show(
                        "Select a status:",
                        [
                            (label, "status:" + str(i))
                            for i, label in enumerate(
                                (
                                    "Draft",
                                    "Evidence collection",
                                    "Ready for review",
                                    "Reviewed",
                                    "Archived",
                                )
                            )
                        ]
                        + [("Home", "home")],
                    )
                elif action.startswith("status:"):
                    statuses = (
                        "Draft",
                        "Evidence collection",
                        "Ready for review",
                        "Reviewed",
                        "Archived",
                    )
                    self.store.set_status(cid, statuses[int(action.split(":")[1])])
                    state.pop("draft_cid", None)
                    await show("Status saved.", detail())
                elif action in ("exportjson", "exportcsv"):
                    fields = self.store.fields(cid)
                    evidence = self.store.conn.execute(
                        "SELECT name,received,bytes,sha256 FROM evidence WHERE cid=? ORDER BY rowid",
                        (cid,),
                    ).fetchall()
                    if action == "exportjson":
                        data = json.dumps(
                            {
                                "case_id": cid,
                                "fields_unverified": dict(zip(FIELDS, fields)),
                                "attachments": [
                                    dict(
                                        zip(
                                            ("name", "received_utc", "bytes", "sha256"),
                                            row,
                                        )
                                    )
                                    for row in evidence
                                ],
                                "notice": "DRAFT — FOR MANUAL REVIEW ONLY; hashes do not prove ownership or authenticity",
                            },
                            ensure_ascii=False,
                            indent=2,
                        ).encode("utf-8")
                        ext = "json"
                    else:
                        output = io.StringIO(newline="")
                        writer = csv.writer(output)

                        def safe(value):
                            value = str(value)
                            return (
                                "'" + value
                                if value.lstrip().startswith(
                                    ("=", "+", "-", "@", "\t", "\r")
                                )
                                else value
                            )

                        writer.writerow(["DRAFT — FOR MANUAL REVIEW ONLY", cid])
                        writer.writerows(
                            (safe(k), safe(v)) for k, v in zip(FIELDS, fields)
                        )
                        writer.writerow(
                            ["Attachment name", "Received UTC", "Bytes", "SHA-256"]
                        )
                        writer.writerows([safe(v) for v in row] for row in evidence)
                        data, ext = output.getvalue().encode("utf-8-sig"), "csv"
                    await msg.reply_document(data, filename=f"case-{cid}.{ext}")
                    await show(ext.upper() + " delivered.", detail())
                elif action == "add":
                    state["mode"] = "add"
                    await show(
                        "Send a note, source URL, or JPG, PNG, PDF, MP4 or TXT (10 MiB maximum). Send images as files to preserve original bytes.",
                        NAV,
                    )
                elif action in ("preview", "export") or action.startswith("draftpage:"):
                    if action == "preview" or state.get("draft_cid") != cid:
                        state["draft"] = self.store.draft(cid, self.zone)
                        state["draft_cid"] = cid
                    draft = state["draft"]
                    if action == "export":
                        await msg.reply_document(
                            draft.encode("utf-8"), filename=f"case-{cid}.txt"
                        )
                        await show("TXT delivered.", detail())
                    else:
                        page = int(action.partition(":")[2] or 0)
                        pages = [
                            draft[i : i + 1800] for i in range(0, len(draft), 1800)
                        ]
                        buttons = [
                            (label, f"draftpage:{idx}")
                            for label, idx in [
                                ("Previous", page - 1),
                                ("Next", page + 1),
                            ]
                            if 0 <= idx < len(pages)
                        ]
                        await show(pages[page], buttons + detail())
                elif action == "confirm" and state.get("mode") == "confirm":
                    cid, created = self.store.save(state["values"], cid)
                    state.clear()
                    state["cid"] = cid
                    await show(
                        ("Saved case " if created else "Duplicate pair. Existing case ")
                        + cid,
                        detail(),
                    )
                elif state.get("mode") == "search" and not q:
                    rows = self.store.search(value)
                    state.clear()
                    state["target"] = "open"
                    await show(
                        "Search results:" if rows else "No matching cases.",
                        [(title[:50], "pick:" + case_id) for case_id, title in rows]
                        + [("Home", "home")],
                    )
                elif state.get("mode") == "remove_monitor" and not q:
                    removed = self.store.remove_monitor(value)
                    state.clear()
                    await show(
                        "Account removed from the watchlist; history retained."
                        if removed
                        else "Account was not in the watchlist.",
                        self.home,
                    )
                elif state.get("mode") == "observe" and not q:
                    parts = value.split()
                    if len(parts) != 2:
                        raise ValueError("Invalid observation")
                    self.store.observe(parts[0], parts[1].upper())
                    state.clear()
                    await show(
                        "Manual observation saved. An unavailable account does not establish a ban or infringement.",
                        self.home,
                    )
                elif state.get("mode") == "form":
                    vals = state["values"]
                    if action == "back" and vals:
                        vals.pop()
                    else:
                        val = "" if action == "skip" else value
                        validate(len(vals), val)
                        vals.append(val)
                    if len(vals) == len(FIELDS):
                        state["mode"] = "confirm"
                        summary = "\n".join(
                            f"{key}: {val or '[not provided]'}"
                            for key, val in zip(FIELDS, vals)
                        )
                        for start in range(0, len(summary), 1800):
                            await msg.reply_text(
                                summary[start : start + 1800],
                                disable_web_page_preview=True,
                            )
                        await show(
                            "Save these details?", [("Confirm", "confirm")] + NAV
                        )
                    else:
                        buttons = (
                            ([("Skip", "skip")] if len(vals) in OPTIONAL else [])
                            + ([("Back", "back")] if vals else [])
                            + NAV
                        )
                        await show(
                            f"Step {len(vals) + 1}/10 · {FIELDS[len(vals)]}", buttons
                        )
                elif state.get("mode") == "add":
                    file = (
                        msg.document
                        or msg.video
                        or (msg.photo[-1] if msg.photo else None)
                    )
                    if file:
                        if not file.file_size or file.file_size > LIMIT:
                            raise ValueError(
                                "File exceeds the limit or has unknown size."
                            )
                        name = getattr(file, "file_name", None) or (
                            "photo.jpg"
                            if msg.photo
                            else "excerpt.mp4"
                            if msg.video
                            else "attachment"
                        )
                        data = bytes(
                            await (
                                await ctx.bot.get_file(file.file_id)
                            ).download_as_bytearray()
                        )
                        if len(data) != file.file_size:
                            raise ValueError(
                                "Downloaded size does not match Telegram metadata."
                            )
                    else:
                        if not value:
                            raise ValueError("Send a supported file or text.")
                        if value.startswith(("http://", "https://")):
                            normalized(value)
                        name, data = "note.txt", value.encode()
                    self.store.attach(cid, name, data)
                    state.pop("draft_cid", None)
                    state.pop("mode", None)
                    await show("Evidence recorded.", detail())
                else:
                    await show("Private evidence tracker", self.home)
        except ValueError:
            await msg.reply_text(
                "Invalid input. Check the field, filename, size or format and try again. Use /cancel to exit."
            )


class PublicRouter:
    """Give each private Telegram user their own database and evidence directory."""

    def __init__(self, admin_ui, base_dir, zone):
        self.admin_ui = admin_ui
        self.base = Path(base_dir)
        self.zone = zone
        self.users = OrderedDict()

    def user_interface(self, uid):
        if uid == self.admin_ui.admin:
            return self.admin_ui
        if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
            raise ValueError("Invalid Telegram user")
        if uid in self.users:
            self.users.move_to_end(uid)
            return self.users[uid]
        if len(self.users) >= 64:
            _, old = self.users.popitem(last=False)
            old.store.conn.close()
        user_dir = self.base / str(uid)
        store = Store(user_dir / "telegram.db", user_dir / "evidence")
        ui = Interface(
            store, uid, self.zone, allow_linked_instagram=False, allow_meta=False
        )
        self.users[uid] = ui
        return ui

    async def handle(self, update, ctx):
        user, chat = update.effective_user, update.effective_chat
        if user and chat and chat.type in ("group", "supergroup"):
            msg = update.effective_message
            text = (msg.text or "").strip() if msg else ""
            if not update.callback_query and text.startswith("/"):
                name = getattr(ctx.bot, "username", None)
                if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_]{5,32}", name):
                    await msg.reply_text(
                        "For private cases and evidence, open the bot in a private chat.",
                        reply_markup=InlineKeyboardMarkup(
                            [
                                [
                                    InlineKeyboardButton(
                                        "Open private chat",
                                        url=f"https://t.me/{name}?start=group",
                                    )
                                ]
                            ]
                        ),
                    )
            return
        if not user or not chat or chat.type != "private" or chat.id != user.id:
            return
        await self.user_interface(user.id).handle(update, ctx)

    def close(self):
        for ui in self.users.values():
            ui.store.conn.close()
        self.users.clear()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    load_dotenv(".env.telegram")
    db = Path(os.getenv("TELEGRAM_DATABASE_PATH", "private-data/telegram.db")).resolve()
    if db == Path(os.getenv("STATE_FILE", "monitor.db")).resolve():
        raise ValueError("Choose a separate Telegram database.")
    store = Store(db, os.getenv("EVIDENCE_DIRECTORY", "private-data/evidence"))
    try:
        if args.init:
            return
        if args.backup:
            with args.backup.open("xb"):
                pass
            target = sqlite3.connect(args.backup)
            try:
                store.conn.backup(target)
            finally:
                target.close()
            return
        token, admin = credentials()
        logging.disable(logging.CRITICAL)
        ui = Interface(
            store, admin, ZoneInfo(os.getenv("BOT_TIMEZONE", "Asia/Kolkata"))
        )
        router = PublicRouter(ui, db.parent / "users", ui.zone)
        asyncio.set_event_loop(asyncio.new_event_loop())

        async def start_monitor(application):
            if ui.instagram.enabled and ui.instagram.token:
                application.bot_data["instagram_task"] = asyncio.create_task(
                    ui.instagram.run(application.bot, admin)
                )

        async def stop_monitor(application):
            task = application.bot_data.get("instagram_task")
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        app = (
            Application.builder()
            .token(token)
            .post_init(start_monitor)
            .post_stop(stop_monitor)
            .build()
        )
        app.add_handler(TypeHandler(Update, router.handle))
        app.add_error_handler(ui.error)
        app.run_polling(
            allowed_updates=["message", "callback_query"], bootstrap_retries=0
        )
    finally:
        if "router" in locals():
            router.close()
        store.conn.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - prevent credential-bearing errors at the CLI boundary
        raise SystemExit(
            "Startup or polling failed. Check local configuration, database and connection."
        ) from None
