"""Private Telegram account, channels, referrals, tenants, and owner operations."""

import os
import re
import secrets
import shutil

from commands import COMMAND_MAP
from i18n import t
from membership import DAY, FIELDS, TIERS, Denied, date, enabled, now, trial_config
from northstar_cards import BLUE, Card
from tenants import TenantManager
from watches import watch_counts

BACK = [("‹ Home", "home")]
ADMIN = [("‹ Admin", "admin")] + BACK
COMMANDS = {
    name: spec.action
    for name, spec in COMMAND_MAP.items()
    if not spec.in_chat_menu and name not in ("recover", "meta")
}
# Ensure legacy member command names stay present for tests
COMMANDS.update(
    {
        "webcode": "webcode",
        "admin": "admin",
        "plans": "plans",
        "profile": "mystatus",
        "invite": "invite",
        "paysupport": "ticket",
        "support": "ticket",
        "terms": "terms",
        "privacy": "privacy",
        "refund": "refund",
        "receipts": "receipts",
        "notifications": "notifications",
    }
)
POLICIES = {
    "privacy": """Privacy · MySocialAgent

We store your Telegram ID, activity, referral source, preferences, subscriptions, receipts and support messages. Cases, attachments and authorized Instagram snapshots are stored separately per account. The operator can access stored data for support, integrity and abuse prevention. Telegram chats are not end-to-end encrypted. Linked accounts use Meta APIs. Optional WhatsApp alerts send the configured number and alert to Meta. Providers process their own payment data.

Case deletion retains original files. Records persist until operator removal. Use /support for access, correction or erasure requests. Transaction records may be retained as legally required. Backup copies expire on rotation. Never send passwords, tokens or sensitive payment details.""",
    "terms": """Terms · MySocialAgent

Use only accounts and evidence you have permission to process. No harassment, impersonation, spam or unauthorized tracking. Watchlist statuses are user-entered. Automated checks cover an authorized professional account only. API availability, alert timing and uninterrupted service are not guaranteed. Hashes verify bytes only. Review exports yourself. Keep independent backups.

Paid terms are fixed 30 or 365 days without automatic renewal. Quotas may restrict new data after expiry. An upgrade starts immediately while existing Pro time continues to run. A lower tier starts after existing access. Report problems via /support.""",
    "refund": """Refunds · MySocialAgent

No automatic renewal. Access expires at the end of the purchased term. Contact /paysupport with your receipt reference for cancellation, duplicate charges, failed delivery or refund review. Do not send card or banking details. Approved full refunds go to the original payment method and revoke the corresponding term. Mandatory consumer rights remain unaffected.""",
}


def simulation_enabled():
    """Guided sandbox verification and demo data are never available in live mode.

    Both conditions are required: ``PAYMENTS_MODE=test`` (which startup already
    restricts to an isolated ``sandbox`` store and a dedicated test bot) *and*
    the explicit ``SIMULATOR_ENABLED`` opt-in. ``SIMULATOR_ENABLED`` alone --
    e.g. flipped on in a live deployment -- must never enable the guided
    WhatsApp verification code or tenant-demo provisioning.
    """
    return (
        os.getenv("PAYMENTS_MODE") == "test"
        and enabled("SIMULATOR_ENABLED")
        and not enabled("PUBLIC_LAUNCH_APPROVED")
    )


def wa_ready(uid):
    return bool(
        os.getenv("WHATSAPP_TOKEN")
        and os.getenv("WHATSAPP_TEMPLATE")
        and re.fullmatch(r"\d+", os.getenv("WHATSAPP_PHONE_ID", ""))
        and re.fullmatch(r"[1-9]\d{7,14}", os.getenv(f"WHATSAPP_TO_{uid}", ""))
    )


def _wa_dest(uid, user):
    return (user["wa_number"] or os.getenv(f"WHATSAPP_TO_{uid}", "")).strip()


def _mask_number(num):
    if not num:
        return "Not connected"
    return ("•" * max(4, len(num) - 4)) + num[-4:]


class MemberPanels:
    def __init__(self, ledger, owner, users):
        self.l = ledger
        self.owner = owner
        self.users = users
        self.billing = None
        self.tenants = TenantManager(ledger, ledger.folder)

    async def handle(self, ui, action, text, ctx, show):
        l = self.l
        uid = ui.admin
        user = l.member(uid)
        lang = user["lang"]
        plan = l.access(uid)
        state = ctx.user_data
        mode = state.get("mode", "")
        if (
            action == "admin"
            or action.startswith("ops:")
            or (not action and mode.startswith("ops:"))
        ):
            if uid != self.owner or not ui.allow_meta:
                raise Denied("Owner access required.")
            await self.admin(action or mode, text, state, show, ctx)
            return True
        if action in POLICIES:
            await show(POLICIES[action], [("Plans", "plans"), ("Support", "ticket")] + BACK)
            return True
        if action == "mystatus":
            targets, cases, size = l.usage(ui)
            wcounts = watch_counts(ui.store.conn)
            active = l.active(uid)
            aq = l.auto_quota(uid)
            t_days, t_watches, _ = trial_config()
            lines = [t(lang, "mystatus_title"), ""]
            if ui.allow_meta:
                lines.append("Plan: <b>Owner · Lifetime</b> (unrestricted workspace)")
            else:
                tier_name = active["tier"] if active else plan["tier"]
                lines.append(f"Plan: <b>{tier_name}</b>")
                if active:
                    rem = max(0, active["stop"] - now())
                    lines.append(
                        f"Remaining: <b>{rem // DAY}d {(rem % DAY) // 3600}h</b>\n"
                        f"Granted: {date(active['start'])}\nExpires: {date(active['stop'])}"
                    )
                else:
                    lines.append("Remaining: — (Free Basic)\nGranted: —\nExpires: —")
            auto_cap = "Unlimited" if (ui.allow_meta or aq["unlimited"]) else str(aq["max_watches"])
            lines.append(
                f"\nScheduled watches: <b>{wcounts['total']}</b> / {auto_cap}\n"
                f"Manual targets: <b>{targets}</b> / {plan['targets']}\n"
                f"Cases: {cases} / {plan['cases']} · Storage: {size / 1048576:.1f} / {plan['mib']} MiB"
            )
            if t_days > 0:
                lines.append(f"\nSandbox trial policy: {t_days} days · {t_watches} eligible IG/TikTok/FB watches (one-time).")
            buttons = [("💎 Plans & Renewal", "plans"), ("🎯 My Targets", "monitor")]
            if self.billing and self.billing.stars:
                buttons.append(("⭐ Buy with Stars", "offers"))
            if self.billing and self.billing.razor:
                buttons.append(("🔑 Web login code", "webcode"))
            await show("\n".join(lines), buttons + BACK, widths=(2, 2))
            return True
        if action == "plans":
            targets, cases, size = l.usage(ui)
            wcounts = watch_counts(ui.store.conn)
            aq = l.auto_quota(uid)
            t_days, t_watches, _ = trial_config()
            lines = [t(lang, "plans_title"), ""]
            if ui.allow_meta:
                lines.append("Owner · unrestricted workspace")
            else:
                auto_cap = "Unlimited" if aq["unlimited"] else str(aq["max_watches"])
                lines.append(
                    f"<b>{aq['tier']}</b> · {wcounts['total']}/{auto_cap} watches · {targets}/{plan['targets']} manual · {cases}/{plan['cases']} cases · {size / 1048576:.1f}/{plan['mib']} MiB"
                )
            for g in l.sql(
                "SELECT * FROM grants WHERE uid=? AND void=0 AND stop>? ORDER BY start LIMIT 4",
                (uid, now()),
            ):
                lines.append(f"{g['tier']} · {date(g['start'])} → {date(g['stop'])}")
            for tier in TIERS:
                p = l.plan(tier)
                tq = l.sql("SELECT * FROM auto_quotas WHERE tier=?", (tier,)).fetchone()
                auto_txt = (
                    "unlimited watches"
                    if (tq and tq["unlimited"])
                    else f"{tq['max_watches'] if tq else 0} scheduled"
                )
                lines.append(
                    f"\n<b>{tier}</b> · {p['targets']} manual · {auto_txt} · {p['cases']} cases · {p['mib']} MiB"
                )
                if p["minutes"]:
                    lines.append(
                        f"Checks from {p['minutes']} min"
                        + (" · Discord" if tier in ("Pro", "Premium") else "")
                        + (" · Priority" if p["priority"] else "")
                        + (" · WhatsApp" if p["whatsapp"] else "")
                    )
            if t_days > 0:
                lines.append(
                    f"\nFirst-start trial (sandbox): {t_days} days · {t_watches} IG/TikTok/FB watches."
                )
            lines += [
                "",
                "Manual watchlists on every plan. Automated checks, Discord and WhatsApp require eligible setup. Contact /support.",
            ]
            keys = [
                ("Redeem code", "redeem"),
                ("My Status", "mystatus"),
                ("Receipts", "receipts"),
                ("Terms", "terms"),
                ("Privacy", "privacy"),
                ("Refunds", "refund"),
                ("Support", "ticket"),
            ]
            if self.billing and self.billing.stars:
                keys.insert(0, ("View Stars pricing", "offers"))
            if ui.allow_meta:
                keys.append(("Administration", "admin"))
            await show(
                "\n".join(lines),
                keys + BACK,
                widths=(2, 2, 2, 2),
                card=Card(
                    "MEMBERSHIP",
                    "Your workspace",
                    "ACCESS & USAGE",
                    aq["tier"].upper() if not ui.allow_meta else "OWNER",
                    "+",
                    BLUE,
                ),
            )
            return True
        if action == "invite":
            name = ctx.bot.username
            if not isinstance(name, str) or not re.fullmatch("[A-Za-z0-9_]{5,32}", name):
                raise Denied("Bot identity unavailable. Try /invite later.")
            url = f"https://t.me/{name}?start=ref_{user['invite']}"
            stats = l.referral_stats(uid)
            lines = [
                t(lang, "invite_title"),
                f"\nYour referral link:\n{url}",
                f"\nFriends joined: <b>{stats['joined']}</b>",
                "Offer: 20% commission on qualifying settled payments + one-time 6h bonus on referred user's first trial.",
                "Payouts: disabled in local/sandbox mode.",
            ]
            if stats["earnings"]:
                lines.append("\nEarnings by currency:")
                for row in stats["earnings"]:
                    cur = row["currency"]
                    net = row["net"] or 0
                    rev = row["reversed"] or 0
                    fmt = (lambda v: f"₹{v / 100:,.2f}") if cur == "INR" else ((lambda v: f"${v / 100:,.2f} USDC") if cur == "USDC" else (lambda v: f"{v} Stars"))
                    lines.append(f"• {cur}: credited {fmt(net)} · reversed {fmt(rev)} ({row['orders']} orders)")
            else:
                lines.append("\nEarnings: none yet.")
            if stats["adjustments"]:
                lines.append("\nRecent adjustments:")
                for adj in stats["adjustments"][:4]:
                    lines.append(f"• {adj['reason']}: {adj['delta_amount']} {adj['currency']}")
            await show("\n".join(lines), [("Copy invite", "copy:" + url), ("My Status", "mystatus")] + BACK)
            return True
        if action == "support":
            await show(
                "MySocialAgent · Help\n\n/add records a manual observation or starts a scheduled watch.\n/cases opens your evidence.\n/mystatus shows plan, UTC expiry and quota.\n/cancel exits any form.\n/paysupport opens a payment ticket.",
                [
                    ("Contact support", "ticket"),
                    ("Command Guide", "cmd:guide"),
                    ("Privacy", "privacy"),
                    ("Terms", "terms"),
                    ("Refunds", "refund"),
                ]
                + BACK,
            )
            return True
        if action in ("redeem", "ticket", "interval", "discordset", "wa:number", "wa:verify", "custombot:request", "enterprise:request"):
            if action in ("wa:number", "wa:verify") and not simulation_enabled():
                raise Denied("Guided WhatsApp verification is sandbox-only. Contact /support for production setup.")
            state.clear()
            state["mode"] = action
            prompts = {
                "redeem": "Send a promotional code.",
                "ticket": "Describe your request in one message (1–800 characters). Exclude passwords, tokens and payment details.",
                "interval": f"Send a monitoring interval in minutes ({plan['minutes']}–1440).",
                "discordset": "Send your Discord webhook URL (https://discord.com/api/webhooks/...) or SEND CLEAR to disconnect.",
                "wa:number": "Send your WhatsApp phone number in international digits without + (e.g. 919876543210).",
                "wa:verify": "Enter the 6-digit verification code shown on screen to confirm opt-in.",
                "custombot:request": "Send your brand name and request details (2–400 characters) for Custom Bot access.",
                "enterprise:request": "Send your organization/brand name and requirements (2–400 characters) for Enterprise access.",
            }
            await show(prompts[action], BACK)
            return True
        if not action and mode in ("redeem", "ticket", "interval", "discordset", "wa:number", "wa:verify", "custombot:request", "enterprise:request"):
            if mode in ("wa:number", "wa:verify") and not simulation_enabled():
                state.clear()
                raise Denied("Guided WhatsApp verification is sandbox-only. Contact /support for production setup.")
            if mode == "ticket":
                if not 1 <= len(text) <= 800:
                    raise Denied("Send 1–800 characters.")
                ticket = l.sql(
                    "INSERT INTO tickets(uid,body,created) VALUES(?,?,?)", (uid, text, now())
                ).lastrowid
                notice = f"Request #{ticket} saved. Replies will arrive here."
            elif mode == "interval":
                if not plan["minutes"] or not plan["minutes"] <= int(text) <= 1440:
                    raise Denied("Outside your plan's interval range.")
                l.sql("UPDATE members SET minutes=? WHERE uid=?", (int(text), uid))
                notice = "Interval saved. Applies after the next scheduled check."
            elif mode == "discordset":
                if text.strip().upper() == "CLEAR":
                    l.sql("UPDATE members SET discord_target='', discord_enabled=0 WHERE uid=?", (uid,))
                    notice = "Discord destination cleared and disabled."
                elif re.fullmatch(r"https://(discord\.com|discordapp\.com)/api/webhooks/\d+/[\w-]+", text.strip()):
                    l.sql("UPDATE members SET discord_target=?, discord_enabled=1 WHERE uid=?", (text.strip(), uid))
                    notice = "Discord destination saved and enabled."
                else:
                    raise Denied("Send a valid Discord webhook URL or CLEAR.")
            elif mode == "wa:number":
                digits = text.strip().lstrip("+")
                if not re.fullmatch(r"[1-9]\d{7,14}", digits):
                    raise Denied("Send 8–15 international digits without +.")
                code = str(secrets.randbelow(900000) + 100000)
                l.sql(
                    "UPDATE members SET wa_number=?, wa_pending_code=?, wa_verified=0, wa=0 WHERE uid=?",
                    (digits, code, uid),
                )
                state.clear()
                state["mode"] = "wa:verify"
                await show(
                    f"Destination ending ••••{digits[-4:]} saved.\n\n"
                    f"Sandbox guided verification code: <code>{code}</code>\n"
                    "Send this 6-digit code to confirm ownership and WhatsApp opt-in consent.",
                    [("Disconnect", "wa:disconnect")] + BACK,
                )
                return True
            elif mode == "wa:verify":
                expected = user["wa_pending_code"]
                if not expected or text.strip() != expected:
                    raise Denied("Verification code mismatch. Try /waconnect again.")
                l.sql(
                    "UPDATE members SET wa_verified=1, wa=1, wa_pending_code='' WHERE uid=?",
                    (uid,),
                )
                state.clear()
                await show(
                    "✓ WhatsApp verified and opted in. Check /wastatus for template and plan readiness.",
                    [("WA Status", "wastatus"), ("Notifications", "notifications")] + BACK,
                )
                return True
            elif mode in ("custombot:request", "enterprise:request"):
                if not 2 <= len(text.strip()) <= 400:
                    raise Denied("Send 2–400 characters.")
                kind = "custombot" if mode.startswith("custombot") else "enterprise"
                l.sql(
                    "INSERT INTO enterprise_requests(uid, kind, brand_name, note, status, created_at) VALUES(?,?,?,?, 'pending', ?)",
                    (uid, kind, text.strip()[:48], text.strip(), now()),
                )
                notice = f"{kind.title()} contact request saved. The operator will follow up via support."
            else:
                tier, start, stop = l.redeem(uid, text)
                notice = f"{tier} · {date(start)} → {date(stop)}"
            state.clear()
            await show(notice, [("Membership", "plans")] + BACK)
            return True
        if action in (
            "notifications",
            "togglemaster",
            "toggleremoved",
            "togglerecovered",
            "togglemute",
            "togglediscord",
            "togglewa",
            "togglenews",
        ):
            if action == "togglewa" and not (
                user["wa"] or ((ui.allow_meta or plan["whatsapp"]) and (wa_ready(uid) or user["wa_verified"]))
            ):
                raise Denied("WhatsApp unavailable.")
            if action == "togglediscord" and not (
                user["discord_enabled"] or ui.allow_meta or plan["tier"] in ("Pro", "Premium")
            ):
                raise Denied("Discord requires Pro, Premium, or Owner access.")
            if action != "notifications":
                field = {
                    "togglemaster": "alerts_master",
                    "toggleremoved": "alert_removed",
                    "togglerecovered": "alert_recovered",
                    "togglemute": "mute",
                    "togglediscord": "discord_enabled",
                    "togglewa": "wa",
                    "togglenews": "news",
                }[action]
                l.sql(f"UPDATE members SET {field}=1-{field} WHERE uid=?", (uid,))
                user = l.member(uid)
                if ui.allow_meta and field in ("mute", "alerts_master"):
                    ui.panels.put("notifications", bool(user["alerts_master"] and not user["mute"]))
            dc_dest = (user["discord_target"] or os.getenv(f"DISCORD_WEBHOOK_{uid}", "")).strip()
            wa_dest = _wa_dest(uid, user)
            lines = [
                t(lang, "notifications_title"),
                f"Master alerts: <b>{'ON' if user['alerts_master'] else 'OFF'}</b>",
                f"Removed alerts: <b>{'ON' if user['alert_removed'] else 'OFF'}</b> · Recovered alerts: <b>{'ON' if user['alert_recovered'] else 'OFF'}</b>",
                f"Telegram channel: <b>{'Muted' if user['mute'] else 'Active'}</b>",
                f"Discord channel: <b>{'Enabled' if user['discord_enabled'] else 'Off'}</b> ({'configured' if dc_dest else 'no webhook'})",
                f"WhatsApp channel: <b>{'Enabled' if user['wa'] else 'Off'}</b> ({_mask_number(wa_dest)})",
                f"Announcements: <b>{'Opted in' if user['news'] else 'Off'}</b>",
            ]
            if ui.allow_linked_instagram:
                lines.append(f"Linked Instagram interval: {ui.instagram.interval // 60} min")
            buttons = [
                ("Master: " + ("ON" if user["alerts_master"] else "OFF"), "togglemaster"),
                ("Telegram: " + ("Muted" if user["mute"] else "ON"), "togglemute"),
                ("Removed: " + ("ON" if user["alert_removed"] else "OFF"), "toggleremoved"),
                ("Recovered: " + ("ON" if user["alert_recovered"] else "OFF"), "togglerecovered"),
                ("Announcements: " + ("ON" if user["news"] else "OFF"), "togglenews"),
                ("WA Connect", "waconnect"),
            ]
            if ui.allow_meta or plan["tier"] in ("Pro", "Premium"):
                buttons.append(("Discord: " + ("ON" if user["discord_enabled"] else "OFF"), "togglediscord"))
                buttons.append(("Set Discord URL", "discordset"))
            if user["wa"] or ((ui.allow_meta or plan["whatsapp"]) and (wa_ready(uid) or user["wa_verified"])):
                buttons.append(("Stop WhatsApp" if user["wa"] else "Opt in to WhatsApp", "togglewa"))
            if ui.allow_linked_instagram:
                buttons.append(("Linked account", "igsummary"))
                if not ui.allow_meta:
                    buttons.append(("Change interval", "interval"))
            await show("\n".join(lines), buttons + BACK, widths=(2, 2, 2, 2))
            return True
        if action in ("waconnect", "wa:disconnect"):
            if action == "wa:disconnect":
                l.sql("UPDATE members SET wa=0, wa_verified=0, wa_number='', wa_pending_code='' WHERE uid=?", (uid,))
                user = l.member(uid)
            wa_dest = _wa_dest(uid, user)
            eligible = bool(ui.allow_meta or plan["whatsapp"])
            lines = [
                t(lang, "waconnect_title"),
                f"Plan eligibility: {'Eligible (' + ('Owner' if ui.allow_meta else plan['tier']) + ')' if eligible else 'Requires Premium'}",
                f"Destination: {_mask_number(wa_dest)}",
                f"Consent & verification: {'Verified & Opted in' if (user['wa'] and (user['wa_verified'] or wa_ready(uid))) else 'Not verified / Opted out'}",
                "",
                "A configured phone number alone never enables WhatsApp delivery; explicit consent and verification are required.",
            ]
            buttons = [("Enter / Update Number", "wa:number"), ("WA Status", "wastatus")]
            if wa_dest or user["wa"]:
                buttons.append(("Disconnect", "wa:disconnect"))
            await show("\n".join(lines), buttons + BACK, widths=(2,))
            return True
        if action == "wastatus":
            wa_dest = _wa_dest(uid, user)
            eligible = bool(ui.allow_meta or plan["whatsapp"])
            gaps = []
            if not eligible:
                gaps.append("Upgrade to Premium (or owner override)")
            if not os.getenv("WHATSAPP_TOKEN"):
                gaps.append("Set valid WHATSAPP_TOKEN")
            if not re.fullmatch(r"\d+", os.getenv("WHATSAPP_PHONE_ID", "")):
                gaps.append("Set numeric WHATSAPP_PHONE_ID")
            if not os.getenv("WHATSAPP_TEMPLATE"):
                gaps.append("Set approved WHATSAPP_TEMPLATE")
            if not wa_dest:
                gaps.append("Connect & verify destination via /waconnect")
            elif not user["wa"]:
                gaps.append("Opt in via /waconnect or /notifications")
            last_del = l.sql(
                "SELECT status, attempts, error_code, updated_at FROM delivery_log WHERE uid=? AND channel='wa' ORDER BY id DESC LIMIT 1",
                (uid,),
            ).fetchone()
            del_txt = (
                f"{last_del['status']} (attempts {last_del['attempts']}, {date(last_del['updated_at'])}"
                + (f", {last_del['error_code']}" if last_del["error_code"] else "")
                + ")"
                if last_del
                else "No WhatsApp delivery attempts recorded"
            )
            tpl_ok = bool(os.getenv("WHATSAPP_TEMPLATE") and os.getenv("WHATSAPP_TOKEN") and os.getenv("WHATSAPP_PHONE_ID"))
            lines = [
                t(lang, "wastatus_title"),
                f"Destination: {_mask_number(wa_dest)}",
                f"Eligibility: {'Yes' if eligible else 'No (Premium required)'}",
                f"Opt-in: {'Enabled' if user['wa'] else 'Disabled'}",
                f"Template ready: {'Configured (' + os.getenv('WHATSAPP_TEMPLATE', '') + ' · ' + os.getenv('WHATSAPP_LANGUAGE', 'en_US') + ')' if tpl_ok else 'Incomplete'}",
                f"Last delivery: {del_txt}",
                "Setup gaps: " + ("; ".join(gaps) if gaps else "None (ready)"),
            ]
            await show("\n".join(lines), [("Connect / Manage", "waconnect"), ("Notifications", "notifications")] + BACK)
            return True
        if action in ("wpresence", "wpresence:toggle", "wpresence:sim:leave", "wpresence:sim:return"):
            if action == "wpresence:toggle":
                l.sql("UPDATE members SET wa_presence_optin=1-wa_presence_optin WHERE uid=?", (uid,))
                user = l.member(uid)
            sim_ok = simulation_enabled()
            provider_ok = bool(os.getenv("WHATSAPP_PRESENCE_PROVIDER"))
            notice = ""
            if action in ("wpresence:sim:leave", "wpresence:sim:return"):
                if not sim_ok:
                    raise Denied("Presence simulation is available only in sandbox/simulator mode.")
                if not (user["wa_presence_optin"] and _wa_dest(uid, user)):
                    raise Denied("Opt in and verify your WhatsApp number first.")
                ev = "LEFT_WHATSAPP" if action.endswith("leave") else "RETURNED_WHATSAPP"
                l.event("sim_wa_presence_" + ev.lower(), uid)
                notice = f"\n\nSimulated event recorded: {ev} for {_mask_number(_wa_dest(uid, user))}."
            lines = [
                "📱 WhatsApp Number Availability (Separate Capability)",
                f"Live provider: {'Configured' if provider_ok else 'Unavailable (no approved live presence signal)'}",
                f"Opt-in: {'Enabled' if user['wa_presence_optin'] else 'Disabled'}",
                f"Verified number: {_mask_number(_wa_dest(uid, user))}",
                "Policy: never infer registration from failed delivery or probe unrelated numbers." + notice,
            ]
            buttons = [("Opt-in: " + ("ON" if user["wa_presence_optin"] else "OFF"), "wpresence:toggle")]
            if sim_ok:
                buttons += [("Sim Leave", "wpresence:sim:leave"), ("Sim Return", "wpresence:sim:return")]
            await show("\n".join(lines), buttons + [("Extras", "extras")] + BACK)
            return True
        if action in ("custombot", "enterprise", "custombot:demo", "tenant:sales") or action.startswith("tenant:toggle:"):
            sim_ok = simulation_enabled()
            if action == "custombot:demo":
                if not sim_ok:
                    raise Denied("Sandbox tenant provisioning is unavailable outside test/simulator mode.")
                self.tenants.provision("acme_watch", uid, "Acme Watch", "Basic", "sim-token-acme-0001", "AcmeWatchTestBot", uid, "Branded alerts by Acme")
                self.tenants.provision("nord_alert", uid, "Nord Alert", "Enterprise", "sim-token-nord-0002", "NordAlertTestBot", uid + 1000, "Nord Enterprise Desk")
                self.tenants.record_sale("acme_watch", 500, "USD_CENTS")
                self.tenants.record_sale("nord_alert", 5500, "USD_CENTS")
            elif action.startswith("tenant:toggle:"):
                tid = action.split(":", 2)[2]
                cur = self.tenants.get(tid)
                if cur["owner_uid"] != uid and not ui.allow_meta:
                    raise Denied("Tenant access denied.")
                self.tenants.set_enabled(tid, not cur["enabled"])
            tenants = self.tenants.list_tenants(None if ui.allow_meta else uid)
            if action == "enterprise":
                title = "🏢 Enterprise Suite ($55/mo reference)"
                desc = "Dedicated branded bot, isolated tenant storage/jobs and sales reporting. Contact required before provisioning."
            elif action == "tenant:sales":
                if not sim_ok:
                    raise Denied("Tenant sales reporting is unavailable outside test/simulator mode.")
                title = "📊 Tenant Sales Report (Sandbox)"
                reports = self.tenants.sales_report(None if ui.allow_meta else uid)
                desc = "\n".join(
                    f"• {r['brand_name']} ({r['tenant_id']}): {'Enabled' if r['enabled'] else 'Disabled'} · {r['sales_count']} sales · ${r['sales_amount']/100:.2f}"
                    for r in reports
                ) or "No tenants provisioned yet."
            else:
                title = "🤖 Custom Bot Add-on ($5/mo reference · requires Basic+)"
                desc = "Branded alerts and isolated customer bot configuration. Sales disabled outside sandbox."
            t_lines = [
                f"• {r['brand_name']} (@{r['bot_username']}): {'ENABLED' if r['enabled'] else 'DISABLED'} · recipient {r['recipient_uid']} · {r['sales_count']} sales"
                for r in tenants
            ]
            buttons = [
                ("Request Custom Bot", "custombot:request"),
                ("Request Enterprise", "enterprise:request"),
            ] + ([
                ("Load 2 Sandbox Tenants", "custombot:demo"),
                ("Tenant Sales Report", "tenant:sales"),
            ] if sim_ok else []) + [
                (("Disable " if r["enabled"] else "Enable ") + r["tenant_id"], "tenant:toggle:" + r["tenant_id"])
                for r in tenants[:4]
            ]
            await show(
                f"{title}\n\n{desc}" + ("\n\nTenants:\n" + "\n".join(t_lines) if t_lines else ""),
                buttons + [("Extras", "extras")] + BACK,
                widths=(2, 2),
            )
            return True
        if self.billing and await self.billing.panel(uid, action, ctx, show):
            return True
        return False

    async def admin(self, action, text, state, show, ctx):
        l = self.l
        sql = l.sql
        announcement = state.get("announcement")
        state.clear()
        if action == "admin":
            members, active, requests, checks = sql(
                "SELECT count(*),sum(seen>?),sum(requests),sum(checks) FROM members", (now() - DAY,)
            ).fetchone()
            counts = dict(
                sql(
                    """SELECT coalesce((SELECT tier FROM grants WHERE grants.uid=members.uid
                AND void=0 AND start<=? AND stop>? ORDER BY tier='Premium' DESC, tier='Pro' DESC, stop DESC LIMIT 1),'Basic'),count(*) FROM members GROUP BY 1""",
                    (now(), now()),
                )
            )
            pending = sql("SELECT count(*) FROM queue WHERE done=0").fetchone()[0]
            review = sql("SELECT count(*) FROM queue WHERE done=-1").fetchone()[0]
            health = "\n".join(f"{k} · {date(v)}" for k, v in sql("SELECT * FROM health"))
            await show(
                f"MySocialAgent · Operations\n\n{members} registered · {active} active in 24h\n"
                + " · ".join(f"{t} {counts.get(t, 0)}" for t in TIERS)
                + f"\n{requests} updates · {checks} checks\n{pending} queued · {review} awaiting review · {shutil.disk_usage(l.folder).free // 1048576} MiB free\n{health}",
                [
                    (s, "ops:" + s.lower())
                    for s in (
                        "Users",
                        "Plans",
                        "Coupons",
                        "Referrals",
                        "Support",
                        "Broadcast",
                        "Payments",
                        "Queue",
                        "Events",
                    )
                ]
                + BACK,
                widths=(2,) * 4,
            )
            return
        parts = action.split(":")
        key = parts[1]
        if key == "plans":
            await show("Choose a plan to edit.", [(t, "ops:plan:" + t) for t in TIERS] + ADMIN)
        elif key == "plan":
            p = l.plan(parts[2])
            values = " ".join(str(p[f]) for f in FIELDS)
            state["mode"] = "ops:save:" + parts[2]
            await show(
                f"{parts[2]} · send updated values in order\n{' '.join(FIELDS)}\n\n{values}\n\nMinutes 0 disables monitoring, otherwise 15–1440. Flags 0/1. INR in rupees. Changes apply immediately.",
                [("Copy values", "copy:" + values)] + ADMIN,
            )
        elif key == "save":
            l.configure(parts[2], list(map(int, text.split())))
            await show("Plan saved.", ADMIN)
        elif key == "queue":
            rows = sql(
                "SELECT id,uid,kind,attempts,due,body FROM queue WHERE done=-1 ORDER BY id LIMIT 8"
            ).fetchall()
            lines = ["Delivery review · needs operator decision"]
            buttons = []
            for row in rows:
                lines.append(
                    f"#{row[0]} · uid {row[1]} · {row[2]} · {row[3]} attempts · {date(row[4])}\n{row[5][:120]}"
                )
                buttons.append((f"Retry #{row[0]}", f"ops:qretry:{row[0]}"))
                buttons.append((f"Drop #{row[0]}", f"ops:qdrop:{row[0]}"))
            if not rows:
                lines.append("No deliveries awaiting review.")
            await show("\n".join(lines), buttons + ADMIN, widths=(2,) * (len(buttons) // 2))
        elif key in ("qretry", "qdrop"):
            qid = int(parts[2])
            update = (
                "UPDATE queue SET done=0,attempts=0,due=? WHERE id=? AND done=-1"
                if key == "qretry"
                else "UPDATE queue SET done=2 WHERE id=? AND done=-1"
            )
            params = (now(), qid) if key == "qretry" else (qid,)
            if not sql(update, params).rowcount:
                raise Denied("Review item already handled.")
            l.event("queue_" + key, qid)
            await show("Queue item " + ("queued for retry." if key == "qretry" else "closed."), ADMIN)
        elif key in ("users", "support", "coupons", "referrals", "events", "payments"):
            page = int(parts[2]) if len(parts) > 2 else 0
            buttons = []
            queries = {
                "users": "SELECT uid,blocked,seen FROM members ORDER BY seen DESC",
                "support": "SELECT id,uid,body FROM tickets WHERE answer IS NULL ORDER BY id",
                "coupons": "SELECT code,tier,remaining,expires FROM coupons ORDER BY rowid DESC",
                "referrals": "SELECT source,ref,count(*) FROM members GROUP BY source,ref ORDER BY 3 DESC",
                "events": "SELECT category,uid,datetime(at,'unixepoch') FROM events ORDER BY rowid DESC",
            }
            heading = key.title()
            if key == "payments":
                heading, query = self.billing.report()
            else:
                query = queries[key]
            rows = sql(query + " LIMIT 9 OFFSET ?", (page * 8,)).fetchall()
            lines = [heading]
            for row in rows[:8]:
                if key == "users":
                    buttons.append(
                        (
                            f"{row[0]} · {l.access(row[0])['tier']}"
                            + (" · blocked" if row[1] else ""),
                            "ops:user:" + str(row[0]),
                        )
                    )
                elif key == "support":
                    buttons.append((f"#{row[0]} · {row[2][:32]}", "ops:reply:" + str(row[0])))
                elif key == "coupons":
                    lines.append(f"{row[0]} · {row[1]} · {row[2]} left · {date(row[3])}")
                else:
                    if key == "payments":
                        from billing import price

                        lines.append(
                            f"{row[0]} · {row[1]} · {row[2]} · {row[3]} · {price(row[4], row[5])}"
                        )
                    else:
                        lines.append(" · ".join(str(v or "—") for v in row))
            if not rows:
                lines.append("No records.")
            if key == "coupons":
                buttons += [("Create or disable code", "ops:coupon")]
            if key == "payments":
                buttons += [("Review full refund", "ops:refund")]
            if page:
                buttons.append(("‹ Previous", f"ops:{key}:{page - 1}"))
            if len(rows) > 8:
                buttons.append(("More ›", f"ops:{key}:{page + 1}"))
            await show("\n".join(lines), buttons + ADMIN)
        elif key == "user":
            uid = int(parts[2])
            user = l.member(uid)
            ui = self.users(uid)
            targets, cases, size = l.usage(ui)
            buttons = (
                []
                if uid == self.owner
                else [
                    ("Unblock" if user["blocked"] else "Block", "ops:block:" + str(uid)),
                    ("Grant access", "ops:grant:" + str(uid)),
                    ("Revoke grants", "ops:revoke:" + str(uid)),
                    ("Manage targets", "ops:targets:" + str(uid)),
                ]
            )
            await show(
                f"{uid} · {l.access(uid)['tier']}\nJoined {date(user['joined'])}\nSeen {date(user['seen'])}\n{targets} targets · {cases} cases · {size / 1048576:.1f} MiB",
                buttons + ADMIN,
            )
        elif key in (
            "block",
            "grant",
            "revoke",
            "targets",
            "coupon",
            "reply",
            "broadcast",
            "refund",
        ):
            prompt = {
                "block": "Send CONFIRM to toggle restriction.",
                "grant": "Send tier and days, e.g. Pro 30.",
                "revoke": "Send CONFIRM to revoke all terms without refund.",
                "coupon": "Send CODE Pro 7 100 30 (days, uses, valid days) or STOP CODE.",
                "broadcast": "Send the announcement to preview (max 800 characters).",
                "refund": "Send the local order reference to review.",
                "reply": "Send a reply (max 800 characters).",
                "targets": "Send a handle to remove. History remains.",
            }[key]
            if key == "reply":
                prompt += (
                    "\n\n" + sql("SELECT body FROM tickets WHERE id=?", (parts[2],)).fetchone()[0]
                )
            if key == "targets":
                prompt += "\n" + ", ".join(
                    "@" + r[0]
                    for r in self.users(int(parts[2])).store.conn.execute(
                        "SELECT username FROM monitors LIMIT 100"
                    )
                )
            state["mode"] = "ops:apply:" + action[4:]
            await show(prompt, ADMIN)
        elif key == "apply":
            op = parts[2]
            uid = int(parts[3]) if len(parts) > 3 else None
            if op in ("block", "grant", "revoke", "targets") and uid == self.owner:
                raise Denied("Owner protected.")
            if op in ("block", "revoke") and text != "CONFIRM":
                raise Denied("No change.")
            if op == "block":
                sql("UPDATE members SET blocked=1-blocked WHERE uid=?", (uid,))
            elif op == "revoke":
                sql("UPDATE grants SET void=1 WHERE uid=?", (uid,))
            elif op == "grant":
                tier, days = text.split()
                with l.atomic():
                    l.grant(uid, tier, int(days), "admin:" + secrets.token_hex(12))
            elif op == "targets":
                if not self.users(uid).store.remove_monitor(text):
                    raise Denied("Target not found.")
            elif op == "coupon":
                if text.startswith("STOP "):
                    sql("UPDATE coupons SET remaining=0 WHERE code=?", (text[5:].upper(),))
                else:
                    code, tier, days, uses, valid = text.split()
                    l.coupon(code.upper(), tier, int(days), int(uses), int(valid))
            elif op in ("broadcast", "reply"):
                if not 1 <= len(text) <= 800:
                    raise Denied("Use 1–800 characters.")
                if op == "broadcast":
                    state["announcement"] = text
                    await show(
                        "Send to opted-in members?\n\n" + text,
                        [("Confirm broadcast", "ops:send")] + ADMIN,
                    )
                    return
                with l.atomic():
                    row = sql(
                        "UPDATE tickets SET answer=? WHERE id=? AND answer IS NULL RETURNING uid",
                        (text, uid),
                    ).fetchone()
                    if not row:
                        raise Denied("Already handled.")
                    l.enqueue(row[0], f"Support #{uid}\n{text}", "support")
            elif op == "refund":
                await self.billing.review(text, show)
                return
            l.event("admin_" + op, uid)
            await show("Saved.", ADMIN)
        elif key == "send":
            if not announcement:
                raise Denied("Preview the announcement first.")
            with l.atomic():
                for row in sql("SELECT uid FROM members WHERE news=1 AND blocked=0"):
                    l.enqueue(row[0], announcement, "news")
            await show("Broadcast queued.", ADMIN)
        elif key == "return":
            status = await self.billing.refund(parts[2], ctx.bot)
            await show(
                {
                    "refunded": "Full refund confirmed. The corresponding term has been revoked.",
                    "refund_failed": "Refund failed. Check the provider dashboard. Access was preserved.",
                }.get(status, "Refund pending. Access stays active until confirmation."),
                ADMIN,
            )
