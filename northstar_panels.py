"""Native Telegram counterparts of the MySocialAgent panels, localization, and command guide."""

import json
import os
import re
import sys
import time
from collections import deque
from datetime import datetime
from html import escape
from pathlib import Path
from uuid import uuid4

from telegram import (
    BotCommandScopeChat,
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaAnimation,
    InputMediaPhoto,
)
from telegram.error import BadRequest

from commands import (
    OWNER_COMMANDS,
    PUBLIC_COMMANDS,
    command_guide_lines,
    localized_menu_commands,
)
from i18n import LANGUAGES, normalize_lang, t
from northstar_cards import AMBER, BLUE, GREEN, INK, RED, Card
from watches import watch_counts

TEMPLATE = (
    "TELEGRAM_BOT_TOKEN=\nTELEGRAM_ADMIN_ID=\n"
    "TELEGRAM_DATABASE_PATH=private-data/telegram.db\n"
    "EVIDENCE_DIRECTORY=private-data/evidence\nBOT_TIMEZONE=Asia/Kolkata"
)


def _truncate_html(text, limit):
    """Shorten an HTML caption without cutting a tag, entity, or open formatting."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    while True:
        cut = re.sub(r"<[^>]*$", "", cut)
        cut = re.sub(r"&[^;]*$", "", cut)
        open_tags = []
        for match in re.finditer(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*>", cut):
            closing, tag = match.groups()
            if closing:
                if tag in open_tags:
                    open_tags.remove(tag)
            else:
                open_tags.append(tag)
        closing = "".join(f"</{tag}>" for tag in reversed(open_tags))
        if len(cut) + len(closing) + 1 <= limit or not cut:
            return cut + closing + "…"
        cut = re.sub(r"(?:<[^>]+>|&[^;]+|[^<&])$", "", cut)


def menu_commands(owner, selected=None, lang="en"):
    return localized_menu_commands(owner, selected, lang)


def keyboard(buttons, stamp, widths):
    items = []
    for label, code in buttons:
        if code.startswith("url:"):
            button = InlineKeyboardButton(label, url=code[4:])
        elif code.startswith("copy:"):
            button = InlineKeyboardButton(label, copy_text=CopyTextButton(code[5:]))
        else:
            button = InlineKeyboardButton(label, callback_data=stamp + "|" + code)
        items.append(button)
    rows = []
    for width in widths:
        rows.append(items[:width])
        items = items[width:]
    return InlineKeyboardMarkup(rows + [[item] for item in items])


class NorthstarPanels:
    def __init__(self, ui):
        self.ui = ui
        self.conn = ui.store.conn
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS panel_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        self.conn.commit()
        self.events = deque(maxlen=80)

    def get(self, key, default):
        row = self.conn.execute("SELECT value FROM panel_settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO panel_settings VALUES (?,?)", (key, json.dumps(value))
            )

    def lang(self):
        if getattr(self.ui, "service", None):
            try:
                return normalize_lang(self.ui.service.l.member(self.ui.admin)["lang"])
            except Exception:
                pass
        return normalize_lang(self.get("language", "en"))

    def event(self, level, message):
        # Callers supply fixed messages only; never exception text or credentials.
        self.events.append((datetime.now(self.ui.zone).strftime("%H:%M:%S"), level, message))

    def check(self):
        ok = self.conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        self.event("INFO" if ok else "ERR", "Database OK" if ok else "Database check failed")
        self.event(
            "INFO" if self.ui.store.root.is_dir() else "WARN",
            "Evidence directory available"
            if self.ui.store.root.is_dir()
            else "Evidence directory missing",
        )
        if self.ui.allow_meta:
            self.event(
                "INFO" if Path(".env.telegram").is_file() else "WARN",
                "Local .env.telegram present"
                if Path(".env.telegram").is_file()
                else "No local .env.telegram; process environment may supply keys",
            )

    async def deliver(self, msg, query, state, body, buttons, *, card=None, widths=(), animation_path=None):
        stamp = uuid4().hex[:16]
        markup = keyboard(buttons, stamp, widths)
        if getattr(self.ui, "service", None):
            state["allowed"] = {
                code for _, code in buttons if not code.startswith(("url:", "copy:"))
            }
        html_body = bool(card or animation_path) or bool(
            re.search(r"</?(b|i|code|strong|em|blockquote|u|s|a\s)[ >/]", body)
        )
        options = dict(reply_markup=markup, parse_mode="HTML" if html_body else None)
        if animation_path and Path(animation_path).is_file() and len(body.encode("utf-16-le")) <= 2048:
            try:
                raw_gif = Path(animation_path).read_bytes()
                if query:
                    media = InputMediaAnimation(raw_gif, caption=body, parse_mode="HTML", filename="header.gif")
                    await query.edit_message_media(media, reply_markup=markup)
                else:
                    await msg.reply_animation(raw_gif, caption=body, filename="header.gif", **options)
                state["stamp"] = stamp
                return
            except (OSError, ValueError, BadRequest):
                self.event("WARN", "Animated header unavailable; fell back to static card.")
        if card and len(body.encode("utf-16-le")) > 2048:
            card = None
        if card:
            try:
                photo = card.render()
                if query:
                    media = InputMediaPhoto(
                        photo, caption=body, parse_mode="HTML", filename="northstar.jpg"
                    )
                    await query.edit_message_media(media, reply_markup=markup)
                else:
                    await msg.reply_photo(photo, caption=body, filename="northstar.jpg", **options)
            except (OSError, ValueError, BadRequest):
                self.event("WARN", "Card unavailable. Sent the text panel.")
                body = f"<b>{'MySocialAgent' if self.ui.service else 'NORTHSTAR'} / {card.section}</b>\n{escape(card.title)}\n\n{body}"
            else:
                state["stamp"] = stamp
                return
        try:
            if query and not msg.photo:
                await query.edit_message_text(body, disable_web_page_preview=True, **options)
            elif query and not card and len(body.encode("utf-16-le")) <= 2048:
                await query.edit_message_caption(caption=body, **options)
            else:
                await msg.reply_text(body, disable_web_page_preview=True, **options)
                if query:
                    state["stamp"] = stamp
                    await query.edit_message_reply_markup(reply_markup=None)
        except BadRequest as exc:
            if "parse entities" not in str(exc).lower():
                raise
            self.event("WARN", "HTML parse failed. Sent the text panel.")
            plain_options = dict(reply_markup=markup)
            plain_body = re.sub(r"<[^>]+>", "", body)
            if query and not msg.photo:
                await query.edit_message_text(plain_body, disable_web_page_preview=True, **plain_options)
            else:
                await msg.reply_text(plain_body, disable_web_page_preview=True, **plain_options)
        state["stamp"] = stamp

    def localized_home_buttons(self, lang):
        return [
            (t(lang, "btn_dashboard"), "dashboard"),
            (t(lang, "btn_targets"), "monitor"),
            (t(lang, "btn_plans"), "plans"),
            (t(lang, "btn_extras"), "extras"),
            (t(lang, "btn_notifications"), "notifications"),
            (t(lang, "btn_settings"), "settings"),
            (t(lang, "btn_commands"), "cmd"),
            (t(lang, "btn_language"), "language"),
            (t(lang, "btn_invite"), "invite"),
            (t(lang, "btn_developer"), "developer"),
            (t(lang, "btn_support"), "support"),
            (t(lang, "btn_refresh"), "home"),
        ]

    async def monitor(self, user, show, notice="", api_ms=None):
        lang = self.lang()
        name = " ".join(
            (
                getattr(user, "full_name", None)
                or getattr(user, "first_name", None)
                or "Telegram user"
            ).split()
        )[:64]
        initials = "".join(word[0] for word in name.split()[:2]).upper()
        uid = str(user.id)
        masked = (uid[:4] if len(uid) > 6 else "") + "••••" + uid[-2:]
        since = self.get("first_seen", None)
        if not since:
            first = self.conn.execute("""
                SELECT min(t) FROM (SELECT min(created) t FROM cases
                    UNION ALL SELECT min(observed) FROM monitor_events
                    UNION ALL SELECT min(created) FROM meta_drafts)
            """).fetchone()[0]
            date = (
                datetime.fromisoformat(first).astimezone(self.ui.zone)
                if first
                else datetime.now(self.ui.zone)
            )
            since = date.strftime("%d %b %Y").upper()
            self.put("first_seen", since)
        manual_counts = dict(self.conn.execute("SELECT status, count(*) FROM monitors GROUP BY status"))
        wcounts = watch_counts(self.conn)
        live = manual_counts.get("ACTIVE", 0) + wcounts["live"]
        unknown = manual_counts.get("UNKNOWN", 0) + wcounts["unknown"]
        down = manual_counts.get("UNAVAILABLE", 0) + wcounts["down"]
        total = sum(manual_counts.values()) + wcounts["total"]
        cases, files = self.conn.execute(
            "SELECT (SELECT count(*) FROM cases), (SELECT count(*) FROM evidence)"
        ).fetchone()
        role = "OWNER" if self.ui.allow_meta else "PRIVATE USER"
        access = "LIFETIME" if self.ui.allow_meta else "PRIVATE CHAT"
        days_left = "∞"
        quota_text = f"{wcounts['total']} auto · {sum(manual_counts.values())} manual"
        if self.ui.service and not self.ui.allow_meta:
            l = self.ui.service.l
            active = l.active(self.ui.admin)
            tier = active["tier"] if active else l.access(self.ui.admin)["tier"]
            access = tier.upper()
            if active:
                rem_sec = max(0, active["stop"] - int(time.time()))
                days_left = f"{rem_sec // 86400}d {(rem_sec % 86400) // 3600}h"
            else:
                days_left = "—"
            aq = l.auto_quota(self.ui.admin)
            limit_s = "∞" if aq["unlimited"] else str(aq["max_watches"])
            quota_text = f"{wcounts['total']}/{limit_s} auto · {sum(manual_counts.values())}/{l.access(self.ui.admin)['targets']} manual"
        card = Card(
            "SOCIAL MONITOR",
            name,
            "TELEGRAM / " + masked,
            role,
            initials or "N",
            INK,
            (live, unknown, down),
            access,
            since,
        )
        linked = self.ui.instagram.enabled and self.ui.instagram.token
        alerts = ("Enabled" if self.get("notifications", True) else "Muted") if linked else "Off"
        if self.ui.service:
            m = self.ui.service.l.member(self.ui.admin)
            if not m["alerts_master"]:
                alerts = "Off"
            elif m["mute"]:
                alerts = "Muted"
            else:
                alerts = "Enabled"
        uptime = int(time.monotonic() - self.ui.started)
        latest_watch = self.conn.execute(
            "SELECT interval_sec, latency_ms, last_attempt FROM watches WHERE removed=0 ORDER BY last_attempt DESC LIMIT 1"
        ).fetchone()
        measured_ms = api_ms if api_ms is not None else (latest_watch[1] if latest_watch else None)
        latency = f" · {measured_ms} ms" if measured_ms is not None else ""
        cycle = f"{latest_watch[0]}s" if latest_watch and latest_watch[0] == 30 else (
            f"{latest_watch[0] // 60}m" if latest_watch else (
                f"{self.ui.instagram.interval // 60}m" if linked else "—"
            )
        )
        gif = os.getenv("HOME_HEADER_GIF", "")
        buttons = self.localized_home_buttons(lang) if lang != "en" else self.ui.home
        caption = (
            f"{t(lang, 'home_title')}\n"
            + (f"\n{escape(notice)}\n" if notice else "")
            + f"\n{t(lang, 'home_account')}\n"
            f"{escape(name)} · <code>{masked}</code>\n"
            f"{role} · {access.title()} ({days_left}) · {quota_text}\n\n"
            f"{t(lang, 'home_watchlist')}\n"
            f"Monitoring <b>{total}</b> target{'s' if total != 1 else ''}"
            + (f" · checked every {cycle}\n" if cycle != "—" else "\n")
            + f"🟢 Live: {live} · 🟡 Unknown: {unknown} · 🔴 Down: {down}\n"
            f"Removed {wcounts['removed_events']} · Recovered {wcounts['recovered_events']} · Alerts {alerts}\n\n"
            f"{t(lang, 'home_system')}\n"
            f"● ONLINE{latency} · up {uptime // 60}m {uptime % 60}s\n"
            f"DATABASE CONNECTED · Cases {cases} · Evidence {files}\n"
            + (f"\n{t(lang, 'home_waiting')}\n" if not total else "")
            + "\n<code>/cmd · /plans · /mystatus · /support</code>"
            + (" · <code>/admin</code>" if self.ui.allow_meta and self.ui.service else "")
        )
        caption = _truncate_html(caption, 980)
        await show(caption, buttons, card=card, animation_path=gif or None)

    async def handle(self, action, ctx, show):
        state = ctx.user_data
        lang = self.lang()
        back = [(t(lang, "btn_back"), "home")]
        if action == "cmd:guide" or action == "help":
            guide = "\n".join(command_guide_lines(lang, self.ui.allow_meta))
            platforms = (
                "Supported platforms:\n"
                "• Instagram (profile Graph API; posts/reels/stories require owned media scopes)\n"
                "• YouTube (channels & videos via official Data API v3)\n"
                "• Reddit (posts incl. moderator removal detection)\n"
                "• Facebook (authorized Pages & posts)\n"
                "• TikTok (approved API scopes or sandbox simulator)\n"
                "• Public Web (SSRF-safe HTTP/HTTPS checks)"
            )
            await show(
                f"<b>{escape(t(lang, 'help_title'))}</b>\n\n{escape(guide)}\n\n{escape(platforms)}",
                [("⌨ Menu Editor", "cmd"), ("🎧 Support", "support"), (t(lang, "btn_home"), "home")],
            )
            return True
        if action == "cmd" or action.startswith("cfg:"):
            catalog = OWNER_COMMANDS if self.ui.allow_meta else PUBLIC_COMMANDS
            draft = state.setdefault(
                "command_draft",
                {
                    "commands": self.get("commands", list(catalog)),
                    "interval": self.get("interval", 30),
                },
            )
            notice = ""
            if action.startswith("cfg:toggle:"):
                key = action.split(":")[-1]
                if key in ("start", "cmd"):
                    notice = "Start and Commands stay enabled so you can always return."
                elif key in catalog:
                    if key in draft["commands"]:
                        draft["commands"].remove(key)
                    else:
                        draft["commands"].append(key)
            elif action.startswith("cfg:interval:"):
                seconds = action.split(":")[-1]
                if seconds in ("15", "30", "60") and self.ui.allow_meta:
                    draft["interval"] = int(seconds)
            elif action == "cfg:reset":
                draft.update(commands=list(catalog), interval=30)
                notice = "Defaults restored in draft. Save Changes to apply."
            elif action == "cfg:save":
                try:
                    if hasattr(self.ui, "typing"):
                        await self.ui.typing(ctx, self.ui.admin)
                    await ctx.bot.set_my_commands(
                        menu_commands(self.ui.allow_meta, draft["commands"], lang),
                        scope=BotCommandScopeChat(self.ui.admin),
                    )
                except Exception:
                    self.event("ERR", "Command menu update failed")
                    notice = "Telegram did not accept the update. Your saved settings were preserved. Try again."
                else:
                    self.put("commands", draft["commands"])
                    if self.ui.allow_meta:
                        self.put("interval", draft["interval"])
                    notice = "✓ Menu saved." + (
                        " Timeout changes apply after restart." if self.ui.allow_meta else ""
                    )
                    self.event("INFO", "Command configuration saved")
            selected = menu_commands(self.ui.allow_meta, draft["commands"], lang)
            payload = "\n".join(f"{c.command} - {c.description}" for c in selected)
            buttons = [
                (f"{'☑' if k in draft['commands'] else '☐'} /{k}", f"cfg:toggle:{k}")
                for k in catalog
            ]
            widths = (2,) * (len(catalog) // 2)
            polling = ""
            if self.ui.allow_meta:
                buttons += [
                    (f"{'●' if draft['interval'] == s else '○'} {s}s", f"cfg:interval:{s}")
                    for s in (15, 30, 60)
                ]
                widths += (3,)
                polling = f"\n\n<b>─── POLLING TIMEOUT ───</b>\n{draft['interval']}s · Telegram poll wait only."
            buttons.append(("💾 Save Changes", "cfg:save"))
            if len(payload) <= 256:
                buttons.append(("▣ Copy Payload", "copy:" + payload))
                widths += (2,)
            else:
                widths += (1,)
            buttons.append(("📖 Guide & Platforms", "cmd:guide"))
            await show(
                f"<b>─── COMMANDS ───</b>   {len(selected)} / {len(catalog)} ENABLED\n"
                "Choose which commands appear in this chat."
                + polling
                + f"\n\n<b>Menu preview · copy the block below</b>\n<pre>{escape(payload)}</pre>"
                + "\n/dashboard · /mystatus · /id · /waconnect · /wastatus · /logs"
                + (" · /recover env · /meta" if self.ui.allow_meta else "")
                + ("\n\n" + notice if notice else ""),
                buttons + [("↺ Reset Defaults", "cfg:reset")] + back,
                widths=widths + (1, 2),
                card=Card(
                    "COMMAND ROUTER",
                    "Bot Command Configuration",
                    "TELEGRAM · LONG POLLING",
                    "ACTIVE",
                    ">_",
                    BLUE,
                ),
            )
            return True
        if action == "recover" or action.startswith("env:"):
            if not self.ui.allow_meta:
                await show("Environment recovery is available to the bot owner only.", back)
                return True
            notice = ""
            if action == "env:ping":
                start = time.monotonic()
                try:
                    if hasattr(self.ui, "typing"):
                        await self.ui.typing(ctx, self.ui.admin)
                    await ctx.bot.get_me()
                except Exception:
                    notice = "Bot API ping failed. Check local credentials and network."
                    self.event("ERR", "Bot API ping failed")
                else:
                    notice = f"Bot API ping OK · {round((time.monotonic() - start) * 1000)} ms"
                    self.event("INFO", "Bot API ping succeeded")
            token_ok = bool(
                re.fullmatch(r"[1-9]\d*:[A-Za-z0-9_-]{20,}", os.getenv("TELEGRAM_BOT_TOKEN", ""))
            )
            owner_ok = bool(re.fullmatch(r"[1-9]\d*", os.getenv("TELEGRAM_ADMIN_ID", "")))
            valid = token_ok and owner_ok
            if action == "env:validate":
                notice = (
                    "✓ Loaded key formats validated." if valid else "Check the invalid keys above."
                )
            await show(
                "<b>─── REQUIRED KEYS ───</b>\n"
                f"{'✅' if token_ok else '❌'} TELEGRAM_BOT_TOKEN · {'Configured' if token_ok else 'Invalid'}\n"
                f"{'✅' if owner_ok else '❌'} TELEGRAM_ADMIN_ID · {'Configured' if owner_ok else 'Invalid'}\n"
                "✅ SQLite · Connected\n"
                "🔒 Long polling · No webhook needed\n\n"
                f"<b>─── BLANK .ENV TEMPLATE ───</b>\n<pre>{TEMPLATE}</pre>\n"
                "Checks use loaded settings. Edit .env.telegram locally and restart. Never send credentials in chat."
                + ("\n\n" + notice if notice else ""),
                [
                    ("✓ Validate Keys", "env:validate"),
                    ("▣ Copy .env", "copy:" + TEMPLATE),
                    ("⚡ Test Bot Ping", "env:ping"),
                    ("Logs", "logs"),
                ]
                + back,
                widths=(2, 2),
                card=Card(
                    "ENV RECOVERY",
                    "Environment Recovery",
                    "TARGET · .env.telegram",
                    "FORMAT OK" if valid else "INVALID",
                    "",
                    AMBER if valid else RED,
                ),
            )
            return True
        if action == "logs" or action.startswith("log:"):
            if action == "log:clear":
                self.events.clear()
            elif action in ("logs", "log:check"):
                self.check()
            parts = action.split(":")
            level = parts[2] if action.startswith("log:filter:") else "ALL"
            if level not in ("ALL", "INFO", "WARN", "ERR"):
                raise ValueError("Invalid filter")
            offset = int(parts[3]) if len(parts) == 4 else 0
            counts = {s: sum(e[1] == s for e in self.events) for s in ("ERR", "WARN", "INFO")}
            counts = {"ALL": len(self.events), **counts}
            icons = {"ERR": "🔴", "WARN": "🟡", "INFO": "🔵"}
            rows = [
                f"{icons[severity]} <code>{at}</code> · <b>{severity}</b> · {escape(text)}"
                for at, severity, text in reversed(self.events)
                if level in ("ALL", severity)
            ]
            buttons = [
                (f"{'• ' if level == s else ''}{s.title()} ({count})", f"log:filter:{s}")
                for s, count in counts.items()
            ]
            pages = [
                (label, f"log:filter:{level}:{start}")
                for label, start in (("← Newer", offset - 8), ("Older →", offset + 8))
                if 0 <= start < len(rows)
            ]
            buttons += pages
            widths = (4,) + ((len(pages),) if pages else ()) + (2,)
            buttons += [("✓ Re-run Check", "log:check"), ("Clear Logs", "log:clear")]
            if self.ui.allow_meta:
                buttons.append(("🔑 Env Recovery", "recover"))
                widths += (2,)
            errors = counts["ERR"]
            await show(
                f"<b>─── RECENT EVENTS ───</b>  {level}\n"
                "Newest first · Up to 80 events per session\n\n"
                + ("\n".join(rows[offset : offset + 8]) or "No matching events.")
                + ("\n\n✓ Self-check complete" if action in ("logs", "log:check") else ""),
                buttons + back,
                widths=widths,
                card=Card(
                    "DIAGNOSTICS",
                    "Error Diagnostics Log",
                    f"RUNTIME · PYTHON {sys.version_info.major}.{sys.version_info.minor} · SESSION",
                    f"{errors} ERROR{'S' if errors != 1 else ''}",
                    "!",
                    RED if errors else GREEN,
                ),
            )
            return True
        if action == "extras":
            buttons = [
                ("New case", "new"),
                ("My cases / Export", "list"),
                ("Add evidence", "list:add"),
                ("Observation history", "monitorhistory"),
                ("Diagnostics", "logs"),
                ("🤖 Custom Bot", "custombot"),
                ("🏢 Enterprise", "enterprise"),
                ("📱 WA Presence", "wpresence"),
            ]
            if self.ui.allow_meta:
                buttons += [("🔑 Env Recovery", "recover"), ("Open Meta Case", "meta")]
            await show(
                f"{t(lang, 'extras_title')}\n\nEvidence tools, exports, diagnostics, WhatsApp presence capability and branded add-ons.",
                buttons + back,
                widths=(2, 2, 2, 2),
            )
            return True
        if action == "developer":
            await show(
                f"{t(lang, 'developer_title')}\n\n"
                "MySocialAgent · Private monitoring & evidence suite\n"
                f"Stack: Python {sys.version_info.major}.{sys.version_info.minor} · python-telegram-bot · asyncio · SQLite · Starlette\n"
                "Mode: Local / Sandbox (no credentials exposed; use Support for contact).",
                [(t(lang, "btn_support"), "support"), (t(lang, "btn_commands"), "cmd:guide")] + back,
            )
            return True
        if action == "language" or action.startswith("lang:"):
            notice = ""
            if action.startswith("lang:"):
                code = normalize_lang(action.split(":", 1)[1])
                self.put("language", code)
                if getattr(self.ui, "service", None):
                    self.ui.service.l.set_language(self.ui.admin, code)
                lang = code
                notice = "\n\n✓ " + t(lang, "lang_saved", name=LANGUAGES[lang][0])
            buttons = [
                (f"{'● ' if code == lang else ''}{flag} {label}", f"lang:{code}")
                for code, (label, flag) in LANGUAGES.items()
            ]
            await show(
                f"{t(lang, 'lang_title')}\n\n{t(lang, 'lang_prompt')}{notice}",
                buttons + back,
                widths=(2, 2, 2, 1),
            )
            return True
        if action in ("notifications", "notify:toggle") and not getattr(self.ui, "service", None):
            if not self.ui.allow_linked_instagram:
                await show(
                    "✦ MySocialAgent / NOTIFICATIONS\n\nManual observations receive immediate replies. Background linked-account alerts are available only to the owner.",
                    back,
                )
                return True
            enabled = self.get("notifications", True)
            if action == "notify:toggle":
                enabled = not enabled
                self.put("notifications", enabled)
            await show(
                "✦ MySocialAgent / NOTIFICATIONS\n\n"
                + f"Linked-account change alerts: {'ENABLED' if enabled else 'MUTED'}\n"
                + "Applies to future scheduled alerts. Monitoring continues when muted.\n"
                + f"Official API integration: {'enabled' if self.ui.instagram.enabled else 'disabled'}",
                [
                    ("Mute alerts" if enabled else "Enable alerts", "notify:toggle"),
                    ("Linked account", "igsummary"),
                ]
                + back,
            )
            return True
        if action == "invite" and not getattr(self.ui, "service", None):
            bot = await ctx.bot.get_me()
            name = getattr(bot, "username", "")
            buttons = (
                [("Open bot", "url:https://t.me/" + name)]
                if isinstance(name, str) and re.fullmatch(r"\w{5,32}", name)
                else []
            )
            await show(
                "✦ MySocialAgent / INVITE\n\nShare the bot link below. Each person gets separate private storage.",
                buttons + back,
            )
            return True
        if action == "support" and not getattr(self.ui, "service", None):
            await show(
                "✦ MySocialAgent / Support\n\n/add @handle — record an observation\n/cases — manage evidence\n/logs — run diagnostics\n/recover env — owner configuration help\n/cancel — leave a form",
                back,
            )
            return True
        return False
