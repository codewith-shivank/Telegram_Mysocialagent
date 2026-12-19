"""Single shared command registry for routing, help, guides, and Telegram menus."""

from dataclasses import dataclass

from telegram import BotCommand

from i18n import t


@dataclass(frozen=True)
class CommandSpec:
    name: str
    action: str
    desc_key: str
    default_desc: str
    owner_only: bool = False
    in_chat_menu: bool = False
    is_reference: bool = False


COMMAND_SPECS = (
    # 16 public chat-menu entries (preserved for existing chat menu compatibility)
    CommandSpec("start", "home", "cmd_start", "Open Monitor Panel", False, True, True),
    CommandSpec("menu", "home", "cmd_menu", "Return to the main menu", False, True, False),
    CommandSpec("add", "observe_cmd", "cmd_add", "Add a target or record a status", False, True, True),
    CommandSpec("list", "monitor", "cmd_list", "View monitored targets", False, True, True),
    CommandSpec("remove", "remove_monitor", "cmd_remove", "Remove a target", False, True, True),
    CommandSpec("monitor", "monitor", "cmd_monitor", "Open the watchlist", False, True, False),
    CommandSpec("history", "monitorhistory", "cmd_history", "Review target history", False, True, False),
    CommandSpec("newcase", "new", "cmd_newcase", "Create a case", False, True, False),
    CommandSpec("cases", "list", "cmd_cases", "Browse cases and evidence", False, True, False),
    CommandSpec("export", "list:export", "cmd_export", "Export a case", False, True, False),
    CommandSpec("status", "status", "cmd_status", "Check system status", False, True, True),
    CommandSpec("settings", "settings", "cmd_settings", "Settings and backups", False, True, False),
    CommandSpec("logs", "logs", "cmd_logs", "Run diagnostics", False, True, False),
    CommandSpec("cmd", "cmd", "cmd_cmd", "Configure this menu", False, True, True),
    CommandSpec("help", "help", "cmd_help", "Show help", False, True, True),
    CommandSpec("cancel", "home", "cmd_cancel", "Cancel and return home", False, True, False),
    # 2 owner-only chat-menu entries
    CommandSpec("recover", "recover", "cmd_recover", "Check local configuration", True, True, False),
    CommandSpec("meta", "meta", "cmd_meta", "Prepare a Meta support draft", True, True, False),
    # Reference commands not in the 16/18 editable menu slots
    CommandSpec("dashboard", "dashboard", "cmd_dashboard", "Status and recent alerts", False, False, True),
    CommandSpec("plans", "plans", "cmd_plans", "Plans, prices and upgrades", False, False, True),
    CommandSpec("extras", "extras", "cmd_extras", "Case tools and add-ons", False, False, True),
    CommandSpec("mystatus", "mystatus", "cmd_mystatus", "Plan, days left and quota", False, False, True),
    CommandSpec("invite", "invite", "cmd_invite", "Invite link and earnings", False, False, True),
    CommandSpec("language", "language", "cmd_language", "Choose interface language", False, False, True),
    CommandSpec("support", "ticket", "cmd_support", "Contact support", False, False, True),
    CommandSpec("id", "id", "cmd_id", "Show your Telegram ID", False, False, True),
    CommandSpec("waconnect", "waconnect", "cmd_waconnect", "WhatsApp setup guide", False, False, True),
    CommandSpec("wastatus", "wastatus", "cmd_wastatus", "WhatsApp bridge status", False, False, True),
    # Existing local member/account commands & aliases
    CommandSpec("webcode", "webcode", "cmd_webcode", "Web checkout sign-in code", False, False, False),
    CommandSpec("admin", "admin", "cmd_admin", "Owner operations dashboard", True, False, False),
    CommandSpec("profile", "mystatus", "cmd_profile", "Membership profile and usage", False, False, False),
    CommandSpec("paysupport", "ticket", "cmd_paysupport", "Payment support ticket", False, False, False),
    CommandSpec("terms", "terms", "cmd_terms", "Terms of service", False, False, False),
    CommandSpec("privacy", "privacy", "cmd_privacy", "Privacy notice", False, False, False),
    CommandSpec("refund", "refund", "cmd_refund", "Refund policy", False, False, False),
    CommandSpec("receipts", "receipts", "cmd_receipts", "Payment receipts and invoices", False, False, False),
    CommandSpec("notifications", "notifications", "cmd_notifications", "Alert switches and channels", False, False, False),
    CommandSpec("developer", "developer", "btn_developer", "Project and developer info", False, False, False),
    CommandSpec("custombot", "custombot", "btn_extras", "Custom Bot add-on", False, False, False),
    CommandSpec("enterprise", "enterprise", "btn_extras", "Enterprise tenant suite", False, False, False),
)

COMMAND_MAP = {spec.name: spec for spec in COMMAND_SPECS}

PUBLIC_COMMANDS = {
    spec.name: (spec.action if spec.action != "observe_cmd" else "observe", spec.default_desc)
    for spec in COMMAND_SPECS
    if spec.in_chat_menu and not spec.owner_only
}
# Keep /help routing compatibility on PUBLIC_COMMANDS if inspected directly
PUBLIC_COMMANDS["help"] = ("support", "Show help")

OWNER_COMMANDS = {
    **PUBLIC_COMMANDS,
    **{
        spec.name: (spec.action, spec.default_desc)
        for spec in COMMAND_SPECS
        if spec.in_chat_menu and spec.owner_only
    },
}

REFERENCE_COMMANDS = tuple(spec.name for spec in COMMAND_SPECS if spec.is_reference)


def resolve_command(command_name, allow_meta=True):
    """Return (action, known) for a slash command without leading '/'."""
    name = (command_name or "").strip().lstrip("/").lower()
    spec = COMMAND_MAP.get(name)
    if not spec:
        return "home", False
    if spec.owner_only and not allow_meta:
        return "owner_only", True
    return spec.action, True


def localized_menu_commands(owner, selected=None, lang="en"):
    catalog = OWNER_COMMANDS if owner else PUBLIC_COMMANDS
    items = []
    for name, (_, default_desc) in catalog.items():
        if selected is None or name in selected or name in ("start", "cmd"):
            spec = COMMAND_MAP[name]
            desc = t(lang, spec.desc_key) if lang != "en" else default_desc
            items.append(BotCommand(name, desc[:256]))
    return items


def command_guide_lines(lang="en", allow_meta=True):
    lines = []
    for spec in COMMAND_SPECS:
        if spec.owner_only and not allow_meta:
            continue
        if spec.is_reference or spec.name in ("status", "settings", "cases", "newcase", "notifications"):
            desc = t(lang, spec.desc_key) if lang != "en" else spec.default_desc
            lines.append(f"/{spec.name} — {desc}")
    return lines
