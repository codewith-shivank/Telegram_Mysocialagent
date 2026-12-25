"""MySocialAgent long-polling service with per-chat evidence stores."""

import argparse
import asyncio
import csv
import io
import json
import logging
import os
import re
import sqlite3
import sys
import time
from collections import OrderedDict, deque
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import Application, TypeHandler

from billing import Billing
from commands import resolve_command
from evidence_store import FIELDS, LIMIT, OPTIONAL, Store, normalized, validate
from i18n import t
from instagram_monitor import InstagramMonitor
from member_panels import MemberPanels
from membership import Denied, Ledger, enabled, now as ledger_now, trial_config
from meta_workflow import MetaWorkflow
from northstar_panels import NorthstarPanels
from providers import platform_capabilities, run_provider_check
from settings import load_settings
from watches import (
    PLATFORMS,
    TARGET_TYPE_LABELS,
    TRIAL_PLATFORMS,
    add_watch,
    duration_str,
    get_watch,
    list_watches,
    local_str,
    parse_target,
    record_check_result,
    remove_watch,
    resolve_remove_candidates,
    toggle_pause_watch,
    utc_str,
)

HOME = [
    ("📊 Dashboard", "dashboard"),
    ("🎯 My Targets", "monitor"),
    ("💎 Plans", "plans"),
    ("✎ Extras", "extras"),
    ("🔔 Notifications", "notifications"),
    ("⚙ Settings", "settings"),
    ("⌨ Commands", "cmd"),
    ("🌐 Language", "language"),
    ("➤ Invite & earn", "invite"),
    ("Developer", "developer"),
    ("🎧 Support", "support"),
    ("⟳ Refresh", "home"),
]

NAV = [("Cancel / Home", "home")]


def authorized(update, admin):
    chat, user = update.effective_chat, update.effective_user
    return bool(user and chat and chat.type == "private" and chat.id == user.id == admin)


def credentials():
    token = os.getenv(
        "TELEGRAM_TEST_BOT_TOKEN" if os.getenv("PAYMENTS_MODE") == "test" else "TELEGRAM_BOT_TOKEN",
        "",
    )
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
    def __init__(self, store, admin, zone, *, allow_linked_instagram=True, allow_meta=True):
        self.store, self.admin, self.zone = store, admin, zone
        self.meta = MetaWorkflow(store)
        self.instagram = (
            InstagramMonitor.from_env(store) if allow_linked_instagram else InstagramMonitor(store)
        )
        self.allow_linked_instagram = allow_linked_instagram
        self.allow_meta = allow_meta
        self.service = None
        self.home = HOME
        self.recent = deque()
        self.started = time.monotonic()
        self.panels = NorthstarPanels(self)

    async def typing(self, ctx, chat_id):
        """Best-effort Telegram typing indicator for slow operations."""
        try:
            await ctx.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except Exception:  # noqa: BLE001 - visual feedback must never break a command
            pass

    async def error(self, update, ctx):
        # Never log exception text: transport errors may embed credential URLs.
        if self.service:
            self.service.l.event("telegram_error")
        kind = type(ctx.error).__name__ if ctx.error else "UnknownError"
        notice = "Telegram operation failed (" + kind + ")."
        if kind == "Conflict":
            notice += " Check for another poller or an active webhook."
        self.panels.event("ERR", notice)
        print(notice, flush=True)

    async def handle(self, update, ctx):
        if not authorized(update, self.admin):
            return
        now_mono = time.monotonic()
        while self.recent and self.recent[0] <= now_mono - 10:
            self.recent.popleft()
        if len(self.recent) >= 20:
            if update.callback_query:
                await update.callback_query.answer("Too many actions. Wait a few seconds.")
            return
        self.recent.append(now_mono)
        state = ctx.user_data
        q = update.callback_query
        msg = update.effective_message
        if not msg:
            return
        chat_id = update.effective_chat.id
        lang = self.panels.lang()
        action = ""
        unknown_cmd = ""
        value = (msg.text or "").strip() if not q else ""
        if q:
            stamp, _, action = (q.data or "").partition("|")
            if stamp != state.get("stamp") or (
                getattr(self, "service", None) and action not in state.get("allowed", ())
            ):
                await q.answer(t(lang, "expired_button"))
                return
            slow = action.startswith(("wchk:", "igcheck", "export", "backupdb"))
            await q.answer("Working…" if slow else None)
        elif value.startswith("/"):
            command = value.split(maxsplit=1)[0].partition("@")[0].lower()
            action, known = resolve_command(command[1:], self.allow_meta)
            if not known:
                unknown_cmd = command
            trial_note = state.pop("_trial_notice", "")
            state.clear()
            if trial_note:
                state["_trial_notice"] = trial_note

        async def show(body, buttons, **options):
            if buttons is self.home:
                options.setdefault("widths", (2,) * 6)
            await self.panels.deliver(msg, q, state, body, buttons, **options)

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
            if self.service and await self.service.handle(self, action, value, ctx, show):
                return
            if not self.allow_meta and (
                action == "meta"
                or (action.startswith("m") and action not in ("monitor", "monitorhistory"))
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
            if await self.panels.handle(action, ctx, show):
                return

            async def home(notice=""):
                trial_note = state.pop("_trial_notice", "")
                state.clear()
                combined = "\n".join(x for x in (notice, trial_note) if x)
                elapsed_ms = round((time.monotonic() - now_mono) * 1000) if q else None
                await self.panels.monitor(
                    update.effective_user, show, combined, elapsed_ms
                )

            def _watch_dict(row):
                cols = [d[0] for d in self.store.conn.execute("SELECT * FROM watches LIMIT 0").description]
                return dict(zip(cols, row))

            def _watch(wid):
                row = get_watch(self.store.conn, wid)
                if not row:
                    raise ValueError("Watch unavailable.")
                return _watch_dict(row)

            def _effective_interval():
                if self.allow_meta:
                    return max(30, int(os.getenv("OWNER_WATCH_INTERVAL", "900")))
                if self.service:
                    plan = self.service.l.access(self.admin)
                    if plan["minutes"]:
                        return 60 * max(plan["minutes"], self.service.l.member(self.admin)["minutes"])
                    active = self.service.l.active(self.admin)
                    if active and active["tier"] == "Trial":
                        return 900
                return 3600

            async def _show_watch_detail(wid, notice=""):
                row = get_watch(self.store.conn, wid)
                if not row:
                    raise ValueError("Watch unavailable.")
                w = _watch_dict(row)
                now_ts = ledger_now()
                events = self.store.conn.execute(
                    "SELECT event_type, to_state, occurred_at, summary FROM watch_events WHERE watch_id=? ORDER BY id DESC LIMIT 5",
                    (wid,),
                ).fetchall()
                ev_lines = [
                    f"• {et} → {ts} · {utc_str(at)}" for et, ts, at, _ in events
                ] or ["No status changes yet. Results appear here after checks run."]
                paused_state = "Paused (expired)" if w["expiry_paused"] else ("Paused" if w["paused"] else "Active")
                if w["removed"]:
                    paused_state = "Removed"
                gloss = {
                    "ACTIVE": "confirmed live",
                    "UNAVAILABLE": "confirmed unavailable",
                    "UNKNOWN": "not confirmed at last check",
                    "PENDING": "waiting for first check",
                    "UNSUPPORTED": "automatic checks not supported for this source",
                }.get(w["status"], "")
                status_line = (
                    f"Status <b>{w['status']}</b>"
                    + (f" — {gloss}" if gloss else "")
                    + f" · {paused_state}"
                )
                lines = [
                    f"<b>Watch #{w['id']}</b> · {escape(w['display_label'])}",
                    f"{PLATFORMS.get(w['platform'], (w['platform'],))[0]} · {TARGET_TYPE_LABELS.get(w['target_type'], w['target_type'])}",
                    f"<code>{escape(w['handle_or_url'])}</code>",
                    "",
                    status_line,
                    f"Latest result {w['latest_result']} · Latency {str(w['latency_ms']) + ' ms' if w['latency_ms'] is not None else '—'}",
                    f"Time in state {duration_str(now_ts - w['state_since'])}",
                    f"Last attempt {utc_str(w['last_attempt'])} ({local_str(w['last_attempt'], self.zone)})",
                    f"Last successful check {utc_str(w['last_success'])}",
                    f"Next eligible check {utc_str(w['next_due'])}",
                    "",
                    "Recent transitions:",
                    *ev_lines,
                ]
                if notice:
                    lines.insert(0, notice + "\n")
                btns = []
                if not w["removed"]:
                    btns = [
                        (t(lang, "btn_check_now"), f"wchk:{wid}"),
                        (t(lang, "btn_resume" if w["paused"] else "btn_pause"), f"wpause:{wid}"),
                        (t(lang, "btn_remove"), f"wrem:{wid}"),
                    ]
                btns.append((t(lang, "btn_back"), "monitor"))
                await show("\n".join(lines), btns, widths=(2, 2))

            async def _offer_watch_draft(parsed):
                """Platform/type/review steps for a watch draft.

                Shared by the guided wizard and direct ``/add <url>`` so both
                handle ambiguous and needs-type parses (which carry no
                ``target_type``/``canonical_key``) instead of crashing.
                """
                if parsed.get("ambiguous"):
                    btns = [
                        (f"{label} ({'Ready' if platform_capabilities(p, types[0])[0] else 'Limited'})", f"wplat:{p}")
                        for p, (label, types) in PLATFORMS.items()
                        if p != "whatsapp_presence"
                    ]
                    await show(t(lang, "add_platform_prompt", target=escape(parsed["handle_or_url"])), btns + NAV, widths=(2, 2, 2))
                elif parsed.get("needs_type"):
                    p = parsed["platform"]
                    btns = [(TARGET_TYPE_LABELS[tt], f"wtype:{tt}") for tt in PLATFORMS[p][1]]
                    await show(t(lang, "add_type_prompt", platform=PLATFORMS[p][0]), btns + NAV, widths=(2,))
                else:
                    cap_ok, cap_note = platform_capabilities(parsed["platform"], parsed["target_type"])
                    interval_sec = _effective_interval()
                    await show(
                        f"{t(lang, 'add_review_title')}\n\n"
                        f"Source: {parsed['handle_or_url']}\n"
                        f"Platform: {PLATFORMS[parsed['platform']][0]} · {TARGET_TYPE_LABELS[parsed['target_type']]}\n"
                        f"Mode: Scheduled watch · Interval: {interval_sec // 60} min\n"
                        f"Provider status: {'Authorized' if cap_ok else 'Simulated / Limited'} ({cap_note})",
                        [(t(lang, "btn_confirm"), "wconfirm"), (t(lang, "btn_edit"), "wedit"), (t(lang, "btn_cancel"), "home")],
                        widths=(2, 1),
                    )

            if unknown_cmd:
                await home(t(lang, "unknown_command", cmd=unknown_cmd))
            elif action == "owner_only":
                await show("Owner access required.", [(t(lang, "btn_home"), "home")])
            elif action == "id":
                uid_str = str(update.effective_user.id)
                if update.effective_chat.type == "private":
                    await show(
                        t(lang, "id_private", uid=uid_str),
                        [("Copy ID", "copy:" + uid_str), (t(lang, "btn_home"), "home")],
                    )
                else:
                    masked = (uid_str[:4] if len(uid_str) > 6 else "") + "••••" + uid_str[-2:]
                    await show(t(lang, "id_masked", masked=masked), [(t(lang, "btn_home"), "home")])
            elif action == "home":
                if value.strip().lower().startswith("/cancel"):
                    await home(t(lang, "cancelled"))
                else:
                    await home()
            elif action == "dashboard":
                cases, attachments, monitors = self.store.dashboard()
                recent_alerts = self.store.conn.execute(
                    """SELECT w.display_label, e.event_type, e.occurred_at
                       FROM watch_events e LEFT JOIN watches w ON w.id=e.watch_id
                       WHERE e.event_type IN ('REMOVED','RECOVERED','BASELINE')
                       ORDER BY e.id DESC LIMIT 6"""
                ).fetchall()
                alert_lines = [
                    f"• {lbl or 'Watch'}: {et} · {utc_str(at)}"
                    for lbl, et, at in recent_alerts
                ] or ["No recent alerts yet."]
                lines = [
                    t(lang, "dashboard_title"),
                    f"Cases: {sum(count for _, count in cases)}",
                    *(f"{status}: {count}" for status, count in cases),
                    f"Attachments: {attachments}",
                    f"Watched accounts: {len(monitors)}",
                    f"Uptime: {int(time.monotonic() - self.started)} seconds",
                    "Database: "
                    + (
                        "OK"
                        if self.store.conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                        else "ERROR"
                    ),
                    "",
                    "Recent alerts:",
                    *alert_lines,
                    *(
                        [f"@{name}: {status} (manual, {date})" for name, status, date in monitors[:20]]
                    ),
                ]
                await show("\n".join(lines), self.panels.localized_home_buttons(lang) if lang != "en" else self.home)
            elif action == "settings":
                await show(
                    f"{t(lang, 'settings_title')}\n\nTimezone · {self.zone}\n"
                    "Storage · Private to this chat\n"
                    "Telegram bot chats are not end-to-end encrypted.",
                    [
                        ("Language", "language"),
                        ("Notifications", "notifications"),
                        ("System Status", "status"),
                        ("My Status", "mystatus"),
                        ("Invite & earn", "invite"),
                        ("Commands", "cmd"),
                    ]
                    + ([("Env Recovery", "recover")] if self.allow_meta else [])
                    + [("Download database backup", "backupdb"), (t(lang, "btn_back"), "home")],
                    widths=(2, 2, 2, 2),
                )
            elif action in ("plans", "mystatus"):
                await show(
                    "<b>Membership</b>\n\n"
                    f"Plan: {'Owner · Lifetime' if self.allow_meta else 'Private workspace'}\n"
                    "Watchlist capacity is managed on this bot.\n"
                    "Storage and evidence are limited by the server disk.",
                    [("Dashboard", "dashboard"), ("Home", "home")],
                )
            elif action == "status":
                _, _, monitors = self.store.dashboard()
                db_ok = self.store.conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                linked = ""
                if self.allow_linked_instagram:
                    linked = "\nInstagram: disabled"
                    if self.instagram.enabled:
                        result = self.instagram.status()[2] or "awaiting first check"
                        linked = (
                            f"\nInstagram: {result}"
                            if self.instagram.token
                            else "\nInstagram: missing token"
                        )
                await show(
                    "MYSOCIALAGENT / STATUS\n\n"
                    f"{'🟢' if db_ok else '🔴'} Database: {'CONNECTED' if db_ok else 'CHECK FAILED'}\n"
                    f"Uptime: {int(time.monotonic() - self.started)}s\n"
                    f"Python: {sys.version_info.major}.{sys.version_info.minor}\n"
                    f"Watchlist: {len(monitors)} targets\n"
                    "Mode: Telegram long polling" + linked,
                    [("Refresh", "status"), ("Logs", "logs"), ("Home", "home")],
                )
            elif action == "backupdb":
                await self.typing(ctx, chat_id)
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
            elif action in ("monitor", "monitorhistory") or action.startswith("watch:"):
                if action == "watch:add":
                    state.clear()
                    state["mode"] = "watch_mode"
                    await show(
                        t(lang, "add_mode_prompt"),
                        [
                            (t(lang, "btn_manual_obs"), "watch:mode:manual"),
                            (t(lang, "btn_sched_watch"), "watch:mode:sched"),
                            (t(lang, "btn_cancel"), "home"),
                        ],
                    )
                    return
                if action == "watch:mode:manual":
                    action = "observe"
                elif action == "watch:mode:sched":
                    state.clear()
                    state["mode"] = "w_target"
                    await show(t(lang, "add_target_prompt"), NAV)
                    return
                offset = 0
                if action.startswith("watch:"):
                    _, action, page = action.split(":")
                    offset = max(0, int(page))
                rows = self.store.conn.execute(
                    "SELECT username,status,observed FROM "
                    + (
                        "monitor_events ORDER BY id DESC"
                        if action == "monitorhistory"
                        else "monitors ORDER BY username"
                    )
                    + " LIMIT 21 OFFSET ?",
                    (offset,),
                ).fetchall()
                history = action == "monitorhistory"
                sched = [] if history else list_watches(self.store.conn, 0, 10)
                lines = ["MYSOCIALAGENT / " + ("HISTORY" if history else "MY TARGETS")]
                if sched:
                    w_icons = {"ACTIVE": "🟢", "UNAVAILABLE": "🔴", "UNKNOWN": "🟡", "PENDING": "⏳", "UNSUPPORTED": "⚪"}
                    lines += ["Scheduled watches:"]
                    for wrow in sched:
                        w = _watch_dict(wrow)
                        pflag = " [paused]" if (w["paused"] or w["expiry_paused"]) else ""
                        lines.append(f"{w_icons.get(w['status'], '•')} #{w['id']} · {w['display_label']} ({w['platform']}) — {w['status']}{pflag}")
                    lines.append("")
                if rows:
                    icons = {"ACTIVE": "🟢", "UNKNOWN": "🟡", "UNAVAILABLE": "🔴"}
                    lines += ["Manual observations · up to 20 shown", ""]
                    lines += [
                        f"{icons[status]} @{name} · {status} · {date[:10]}"
                        for name, status, date in rows[:20]
                    ]
                elif not sched:
                    lines.append(
                        "No observations recorded yet."
                        if history
                        else "Nothing here yet. Tap Add to create a watch or record an observation."
                    )
                buttons = [(t(lang, "btn_add"), "watch:add"), (t(lang, "btn_remove"), "remove_monitor")]
                buttons += [("My Targets", "monitor") if history else ("History", "monitorhistory")]
                if self.allow_linked_instagram:
                    buttons.append(("Linked account", "igsummary"))
                for wrow in sched[:6]:
                    w = _watch_dict(wrow)
                    buttons.append((f"#{w['id']} {w['display_label'][:18]}", f"wd:{w['id']}"))
                if offset:
                    buttons.append(("‹ Previous", f"watch:{action}:{offset - 20}"))
                if len(rows) > 20:
                    buttons.append(("More ›", f"watch:{action}:{offset + 20}"))
                buttons.append((t(lang, "btn_back"), "home"))
                await show(
                    "\n".join(lines),
                    buttons,
                    widths=(2, 2) if self.allow_linked_instagram else (2,),
                )
            elif action.startswith("wd:"):
                await _show_watch_detail(int(action.split(":")[1]))
            elif action.startswith("wchk:"):
                await self.typing(ctx, chat_id)
                wid = int(action.split(":")[1])
                w = _watch(wid)
                now_ts = ledger_now()
                if w["next_due"] and now_ts < w["next_due"]:
                    await _show_watch_detail(
                        wid,
                        f"⏳ Cooldown active. Next eligible check: {utc_str(w['next_due'])}",
                    )
                else:
                    outcome, latency_ms = await run_provider_check(w)
                    event = record_check_result(self.store.conn, wid, outcome, now_ts, latency_ms=latency_ms)
                    if event and self.service:
                        from workers import enqueue_watch_alerts
                        enqueue_watch_alerts(self.service.l, self.admin, event, is_owner=self.allow_meta)
                    await _show_watch_detail(wid, f"✓ Checked now ({outcome.state} · {latency_ms} ms)")
            elif action.startswith("wpause:"):
                wid = int(action.split(":")[1])
                paused = toggle_pause_watch(self.store.conn, wid, ledger_now())
                await _show_watch_detail(wid, "⏸ Watch paused." if paused else "▶ Watch resumed.")
            elif action.startswith("wrem:"):
                wid = int(action.split(":")[1])
                w = _watch(wid)
                await show(
                    t(lang, "remove_confirm", wid=wid, label=w["display_label"]),
                    [(t(lang, "btn_confirm"), f"wremok:{wid}"), (t(lang, "btn_cancel"), f"wd:{wid}")],
                )
            elif action.startswith("wremok:"):
                wid = int(action.split(":")[1])
                remove_watch(self.store.conn, wid, ledger_now())
                await home(t(lang, "remove_done", wid=wid))
            elif action.startswith("wrempick:"):
                _, kind, target = action.split(":", 2)
                if kind == "w":
                    wid = int(target)
                    w = _watch(wid)
                    await show(
                        t(lang, "remove_confirm", wid=wid, label=w["display_label"]),
                        [(t(lang, "btn_confirm"), f"wremok:{wid}"), (t(lang, "btn_cancel"), "monitor")],
                    )
                else:
                    removed = self.store.remove_monitor(target)
                    await home("✓ Target removed. History retained." if removed else "Target was not on your watchlist.")
            elif action.startswith("wplat:") or action.startswith("wtype:") or action in ("wconfirm", "wedit"):
                draft = state.get("watch_draft")
                if not draft:
                    await home(t(lang, "expired_button"))
                    return
                if action == "wedit":
                    state["mode"] = "w_target"
                    await show(t(lang, "add_target_prompt"), NAV)
                    return
                if action.startswith("wplat:"):
                    draft["platform"] = action.split(":", 1)[1]
                    draft["parsed"] = parse_target(draft["raw"], platform=draft["platform"])
                elif action.startswith("wtype:"):
                    draft["target_type"] = action.split(":", 1)[1]
                    # The needs-type path reaches here without a prior wplat tap,
                    # so fall back to the platform inferred during draft creation.
                    draft["platform"] = draft.get("platform") or draft["parsed"].get("platform")
                    draft["parsed"] = parse_target(
                        draft["raw"], platform=draft["platform"], target_type=draft["target_type"]
                    )
                parsed = draft["parsed"]
                if parsed.get("ambiguous"):
                    btns = [
                        (f"{label} ({'Ready' if platform_capabilities(p, types[0])[0] else 'Limited'})", f"wplat:{p}")
                        for p, (label, types) in PLATFORMS.items()
                        if p != "whatsapp_presence"
                    ]
                    await show(t(lang, "add_platform_prompt", target=escape(parsed["handle_or_url"])), btns + NAV, widths=(2, 2, 2))
                    return
                if parsed.get("needs_type"):
                    p = parsed["platform"]
                    btns = [(TARGET_TYPE_LABELS[tt], f"wtype:{tt}") for tt in PLATFORMS[p][1]]
                    await show(t(lang, "add_type_prompt", platform=PLATFORMS[p][0]), btns + NAV, widths=(2,))
                    return
                if action == "wconfirm":
                    # Recheck quota, permissions & duplicates at confirmation
                    if self.service and not self.allow_meta:
                        aq = self.service.l.auto_quota(self.admin)
                        active_used = self.store.conn.execute("SELECT count(*) FROM watches WHERE removed=0").fetchone()[0]
                        if not aq["unlimited"] and active_used >= aq["max_watches"]:
                            raise Denied(f"{aq['tier']} watch limit reached ({aq['max_watches']}). See /plans.")
                        if aq["allowed_platforms"] is not None and parsed["platform"] not in aq["allowed_platforms"]:
                            raise Denied(f"{parsed['platform'].title()} is not included in {aq['tier']}.")
                    interval_sec = _effective_interval()
                    wid, created = add_watch(
                        self.store.conn,
                        parsed,
                        interval_sec,
                        ledger_now(),
                        trial_eligible=(parsed["platform"] in TRIAL_PLATFORMS),
                    )
                    state.clear()
                    if not created:
                        await _show_watch_detail(wid, t(lang, "add_duplicate", wid=wid))
                    else:
                        await _show_watch_detail(wid, t(lang, "add_saved", wid=wid))
                    return
                # Show review card
                cap_ok, cap_note = platform_capabilities(parsed["platform"], parsed["target_type"])
                interval_sec = _effective_interval()
                existing = self.store.conn.execute(
                    "SELECT id FROM watches WHERE canonical_key=? AND removed=0", (parsed["canonical_key"],)
                ).fetchone()
                if existing:
                    state.clear()
                    await _show_watch_detail(existing[0], t(lang, "add_duplicate", wid=existing[0]))
                    return
                await show(
                    f"{t(lang, 'add_review_title')}\n\n"
                    f"Source: {parsed['handle_or_url']}\n"
                    f"Platform: {PLATFORMS[parsed['platform']][0]} · {TARGET_TYPE_LABELS[parsed['target_type']]}\n"
                    f"Mode: Scheduled watch · Interval: {interval_sec // 60} min\n"
                    f"Provider status: {'Authorized' if cap_ok else 'Simulated / Limited'} ({cap_note})\n"
                    "Alerts: follows /notifications master, Removed & Recovered switches.",
                    [
                        (t(lang, "btn_confirm"), "wconfirm"),
                        (t(lang, "btn_edit"), "wedit"),
                        (t(lang, "btn_cancel"), "home"),
                    ],
                    widths=(2, 1),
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
                await self.typing(ctx, chat_id)
                result, _ = await self.instagram.check()
                if self.service and result in ("OK", "UNKNOWN"):
                    self.service.l.sql(
                        "UPDATE members SET checks=checks+1 WHERE uid=?", (self.admin,)
                    )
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
            elif action in ("observe_cmd", "remove_monitor", "observe") or (
                not q and state.get("mode") in ("remove_monitor", "observe", "w_target")
            ):
                if state.get("mode") == "w_target" and not action:
                    parsed = parse_target(value)
                    state["watch_draft"] = {"raw": value, "parsed": parsed}
                    state.pop("mode", None)
                    await _offer_watch_draft(parsed)
                    return
                mode = action or state["mode"]
                parts = value.split()[1:] if action else value.split()
                if action == "observe_cmd" and not parts:
                    state.clear()
                    state["mode"] = "watch_mode"
                    await show(
                        t(lang, "add_mode_prompt"),
                        [
                            (t(lang, "btn_manual_obs"), "watch:mode:manual"),
                            (t(lang, "btn_sched_watch"), "watch:mode:sched"),
                            (t(lang, "btn_cancel"), "home"),
                        ],
                    )
                elif action == "observe_cmd" and len(parts) == 1 and parts[0].startswith(("http://", "https://")):
                    parsed = parse_target(parts[0])
                    state.clear()
                    state["watch_draft"] = {"raw": parts[0], "parsed": parsed}
                    await _offer_watch_draft(parsed)
                elif action in ("observe", "remove_monitor") and not parts:
                    state.clear()
                    state["mode"] = mode
                    await show(
                        "＋ Add Target\n\nSend @username, optionally followed by ACTIVE, UNKNOWN or UNAVAILABLE.\n\n"
                        "Example · @example ACTIVE\nThis saves a manual observation. The default is UNKNOWN."
                        if mode == "observe"
                        else t(lang, "remove_prompt"),
                        NAV,
                    )
                elif mode in ("observe", "observe_cmd") and len(parts) in (1, 2):
                    status = parts[1].upper() if len(parts) == 2 else "UNKNOWN"
                    if self.service:
                        self.service.l.check(self, "targets", parts[0])
                    self.store.observe(parts[0], status)
                    await home(f"✓ Manual observation saved · {status}")
                elif mode == "remove_monitor" and len(parts) == 1:
                    res = resolve_remove_candidates(self.store.conn, parts[0])
                    if res["ambiguous"]:
                        btns = [
                            (f"Remove Watch #{w[0]} ({w[1]})", f"wrempick:w:{w[0]}")
                            for w in res["watches"]
                        ] + [
                            (f"Remove manual @{m[0]}", f"wrempick:m:{m[0]}")
                            for m in res["manuals"]
                        ]
                        await show("Multiple targets match. Choose which one to remove:", btns + NAV)
                    elif res["watches"]:
                        w = res["watches"][0]
                        await show(
                            t(lang, "remove_confirm", wid=w[0], label=w[1]),
                            [(t(lang, "btn_confirm"), f"wremok:{w[0]}"), (t(lang, "btn_cancel"), "monitor")],
                        )
                    else:
                        removed = self.store.remove_monitor(parts[0])
                        await home(
                            "✓ Target removed. History retained."
                            if removed
                            else "Target was not on your watchlist."
                        )
                else:
                    raise ValueError("Invalid target")
            elif action in ("new", "edit"):
                cid = state.get("cid") if action == "edit" else None
                state.clear()
                state.update(mode="form", values=[], cid=cid)
                await show(
                    "Step 1/10 · " + FIELDS[0] + (" (replace case details)" if cid else ""),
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
                buttons = [(self.store.fields(cid)[0][:50], "pick:" + cid) for (cid,) in rows[:8]]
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
                    state.pop("mode", None)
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
                    await show("Case record deleted; evidence files remain on disk.", self.home)
                elif action in ("exportzip", "exportpdf"):
                    await self.typing(ctx, chat_id)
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
                    await self.typing(ctx, chat_id)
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
                                if value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r"))
                                else value
                            )

                        writer.writerow(["DRAFT — FOR MANUAL REVIEW ONLY", cid])
                        writer.writerows((safe(k), safe(v)) for k, v in zip(FIELDS, fields))
                        writer.writerow(["Attachment name", "Received UTC", "Bytes", "SHA-256"])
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
                        await self.typing(ctx, chat_id)
                        await msg.reply_document(draft.encode("utf-8"), filename=f"case-{cid}.txt")
                        await show("TXT delivered.", detail())
                    else:
                        page = int(action.partition(":")[2] or 0)
                        pages = [draft[i : i + 1800] for i in range(0, len(draft), 1800)]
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
                    if self.service and not cid:
                        self.service.l.check(self, "cases")
                    cid, created = self.store.save(state["values"], cid)
                    state.clear()
                    state["cid"] = cid
                    await show(
                        ("Saved case " if created else "Duplicate pair. Existing case ") + cid,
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
                            f"{key}: {val or '[not provided]'}" for key, val in zip(FIELDS, vals)
                        )
                        for start in range(0, len(summary), 1800):
                            await msg.reply_text(
                                summary[start : start + 1800],
                                disable_web_page_preview=True,
                            )
                        await show("Save these details?", [("Confirm", "confirm")] + NAV)
                    else:
                        buttons = (
                            ([("Skip", "skip")] if len(vals) in OPTIONAL else [])
                            + ([("Back", "back")] if vals else [])
                            + NAV
                        )
                        await show(f"Step {len(vals) + 1}/10 · {FIELDS[len(vals)]}", buttons)
                elif state.get("mode") == "add":
                    file = msg.document or msg.video or (msg.photo[-1] if msg.photo else None)
                    if file:
                        if not file.file_size or file.file_size > LIMIT:
                            raise ValueError("File exceeds the limit or has unknown size.")
                        if self.service:
                            self.service.l.check(self, "mib", file.file_size)
                        name = getattr(file, "file_name", None) or (
                            "photo.jpg"
                            if msg.photo
                            else "excerpt.mp4"
                            if msg.video
                            else "attachment"
                        )
                        data = bytes(
                            await (await ctx.bot.get_file(file.file_id)).download_as_bytearray()
                        )
                        if len(data) != file.file_size:
                            raise ValueError("Downloaded size does not match Telegram metadata.")
                    else:
                        if not value:
                            raise ValueError("Send a supported file or text.")
                        if value.startswith(("http://", "https://")):
                            normalized(value)
                        name, data = "note.txt", value.encode()
                        if self.service:
                            self.service.l.check(self, "mib", len(data))
                    self.store.attach(cid, name, data)
                    state.pop("draft_cid", None)
                    state.pop("mode", None)
                    await show("Evidence recorded.", detail())
                else:
                    await home()
        except Denied as error:
            await msg.reply_text(str(error))
        except sqlite3.OperationalError:
            self.panels.event("ERR", "Database temporarily unavailable")
            await msg.reply_text(
                "Storage is temporarily busy or unavailable. Try again in a moment; use /cancel to exit."
            )
        except (ValueError, IndexError, KeyError):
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
        self.service = None
        self.global_window = deque()
        self.inflight = {}
        self.evicted = []

    def pin(self, uid):
        self.inflight[uid] = self.inflight.get(uid, 0) + 1

    def unpin(self, uid):
        remaining = self.inflight.get(uid, 0) - 1
        if remaining > 0:
            self.inflight[uid] = remaining
            return
        self.inflight.pop(uid, None)
        for entry in list(self.evicted):
            if entry[0] == uid:
                self.evicted.remove(entry)
                entry[1].store.conn.close()

    def connect(self, ledger):
        self.service = MemberPanels(ledger, self.admin_ui.admin, self.user_interface)
        self.admin_ui.service = self.service
        return self.service

    def user_interface(self, uid):
        if uid == self.admin_ui.admin:
            return self.admin_ui
        if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
            raise ValueError("Invalid Telegram user")
        if uid in self.users:
            self.users.move_to_end(uid)
            return self.users[uid]
        if len(self.users) >= 64:
            # Never evict a workspace whose connection is in use by an in-flight callback.
            for candidate, old in self.users.items():
                if self.inflight.get(candidate, 0):
                    continue
                del self.users[candidate]
                old.store.conn.close()
                break
        user_dir = self.base / str(uid)
        store = Store(user_dir / "telegram.db", user_dir / "evidence")
        ui = Interface(store, uid, self.zone, allow_linked_instagram=False, allow_meta=False)
        ui.service = self.service
        self.users[uid] = ui
        return ui

    async def handle(self, update, ctx):
        if self.service and self.service.billing and await self.service.billing.telegram(update):
            return
        user, chat = update.effective_user, update.effective_chat
        if user and chat and chat.type in ("group", "supergroup"):
            if self.service and not enabled("PUBLIC_LAUNCH_APPROVED"):
                return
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
        if self.service:
            from workers import linked

            l = self.service.l
            uid = user.id
            owner = uid == self.admin_ui.admin
            if (
                not owner
                and not enabled("PUBLIC_LAUNCH_APPROVED")
                and str(uid) not in os.getenv("TESTER_IDS", "").split(",")
            ):
                return
            now_mono = time.monotonic()
            while self.global_window and self.global_window[0] <= now_mono - 1:
                self.global_window.popleft()
            if not owner:
                if len(self.global_window) >= 20:
                    return
                self.global_window.append(now_mono)
            msg = update.effective_message
            parts = (getattr(msg, "text", None) or "").split()
            payload = parts[1] if len(parts) == 2 and parts[0].split("@")[0] == "/start" else ""
            member = l.register(uid, payload)
            if len(parts) >= 1 and parts[0].split("@")[0] == "/start" and not update.callback_query:
                granted, _, bonus_h = l.grant_trial_if_eligible(uid)
                if granted:
                    _, t_watches, _ = trial_config()
                    note = t(member["lang"], "trial_granted", watches=t_watches)
                    if bonus_h:
                        note += " (+6h referral bonus)"
                    ctx.user_data["_trial_notice"] = note
            if member["blocked"]:
                command = parts[0].lower() if parts else ""
                ticket_input = (
                    ctx.user_data.get("mode") == "ticket"
                    and command
                    and not command.startswith("/")
                )
                if update.callback_query or (
                    not ticket_input
                    and command not in ("/paysupport", "/support", "/privacy", "/terms", "/refund")
                ):
                    return
            ui = self.user_interface(uid)
            if not owner:
                ui.instagram = linked(l, uid, ui.store)
                ui.allow_linked_instagram = ui.instagram.enabled
        self.pin(user.id)
        try:
            await self.user_interface(user.id).handle(update, ctx)
        finally:
            self.unpin(user.id)

    def close(self):
        for ui in self.users.values():
            ui.store.conn.close()
        for _, ui in self.evicted:
            ui.store.conn.close()
        self.users.clear()
        self.evicted.clear()
        self.inflight.clear()


def _prepare_store(args):
    load_settings()
    db = Path(os.getenv("TELEGRAM_DATABASE_PATH", "private-data/telegram.db")).resolve()
    if db.name == "members.db" or (
        os.getenv("PAYMENTS_MODE") == "test" and db.parent.name != "sandbox"
    ):
        raise ValueError("Choose a separate evidence database.")
    if db == Path(os.getenv("STATE_FILE", "monitor.db")).resolve():
        raise ValueError("Choose a separate Telegram database.")
    root = Path(os.getenv("EVIDENCE_DIRECTORY", "private-data/evidence")).resolve()
    if os.getenv("PAYMENTS_MODE") == "test" and not root.is_relative_to(db.parent):
        raise ValueError("Use sandbox evidence folder")
    return db, Store(db, root)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()

    mutex_handle = None
    if not args.init and not args.backup and os.name == "nt":
        import ctypes

        mutex_handle = ctypes.windll.kernel32.CreateMutexW(
            None, True, "Local\\PrivateTelegramEvidenceBotPython"
        )
        if not mutex_handle:
            raise RuntimeError("Could not create the Telegram bot instance lock.")
        if ctypes.windll.kernel32.GetLastError() == 183:
            ctypes.windll.kernel32.CloseHandle(mutex_handle)
            raise RuntimeError("A Telegram evidence bot is already running.")

    try:
        db, store = _prepare_store(args)
    except BaseException:
        if mutex_handle:
            import ctypes

            ctypes.windll.kernel32.ReleaseMutex(mutex_handle)
            ctypes.windll.kernel32.CloseHandle(mutex_handle)
        raise
    try:
        if args.init:
            ledger = Ledger(db.parent)
            Billing(ledger)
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
        ui = Interface(store, admin, ZoneInfo(os.getenv("BOT_TIMEZONE", "Asia/Kolkata")))
        router = PublicRouter(ui, db.parent / "users", ui.zone)
        ledger = Ledger(db.parent)
        service = router.connect(ledger)
        service.billing = Billing(ledger)
        asyncio.set_event_loop(asyncio.new_event_loop())

        async def start_monitor(application):
            from workers import run_jobs

            application.bot_data["jobs"] = asyncio.create_task(
                run_jobs(ledger, application.bot, admin, db, store.root, service.billing)
            )
            ledger.register(admin)
            if ui.instagram.enabled and ui.instagram.token:
                application.bot_data["instagram_task"] = asyncio.create_task(
                    ui.instagram.run(
                        application.bot, admin, lambda: ui.panels.get("notifications", True), ledger
                    )
                )

        async def stop_monitor(application):
            jobs = application.bot_data["jobs"]
            jobs.cancel()
            await asyncio.gather(jobs, return_exceptions=True)
            task = application.bot_data.get("instagram_task")
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        builder = Application.builder()
        if service.billing.mode == "test":
            builder.base_url(lambda t: "https://api.telegram.org/bot" + t + "/test")
            builder.base_file_url(lambda t: "https://api.telegram.org/file/bot" + t + "/test")
        app = builder.token(token).post_init(start_monitor).post_stop(stop_monitor).build()
        app.add_handler(TypeHandler(Update, router.handle))
        app.add_error_handler(ui.error)
        app.run_polling(
            allowed_updates=["message", "callback_query", "pre_checkout_query"],
            bootstrap_retries=3,
            timeout=ui.panels.get("interval", 30),
        )
    finally:
        if "router" in locals():
            router.close()
        if "ledger" in locals():
            ledger.db.close()
        store.conn.close()
        if mutex_handle:
            import ctypes

            ctypes.windll.kernel32.ReleaseMutex(mutex_handle)
            ctypes.windll.kernel32.CloseHandle(mutex_handle)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - never print credential-bearing exception text
        print(
            "Startup or polling failed (" + type(exc).__name__ + "). "
            "Check local configuration, database and connection.",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1) from None
