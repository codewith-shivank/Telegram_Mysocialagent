"""Isolated Custom Bot & Enterprise multi-tenant registry, branding, sales, and poller locks."""

import hashlib
import re
from pathlib import Path

from evidence_store import Store
from membership import Denied, Ledger, now


class TenantManager:
    """Manages isolated branded tenant workspaces, tokens, jobs, and sales."""

    def __init__(self, ledger, base_folder):
        self.l = ledger
        self.base = Path(base_folder) / "tenants"
        self.base.mkdir(parents=True, exist_ok=True)
        self._active_token_digests = set()

    @staticmethod
    def token_digest(token):
        if not token or len(token) < 12:
            raise Denied("Invalid bot token.")
        return hashlib.sha256(token.encode()).hexdigest()

    def tenant_store(self, tenant_id):
        if not re.fullmatch(r"[a-z0-9_-]{2,32}", tenant_id):
            raise Denied("Invalid tenant ID.")
        root = self.base / tenant_id
        return Store(root / "telegram.db", root / "evidence")

    def tenant_ledger(self, tenant_id):
        if not re.fullmatch(r"[a-z0-9_-]{2,32}", tenant_id):
            raise Denied("Invalid tenant ID.")
        return Ledger(self.base / tenant_id)

    def provision(
        self,
        tenant_id,
        owner_uid,
        brand_name,
        tier_required,
        token,
        bot_username,
        recipient_uid,
        footer="",
    ):
        if not re.fullmatch(r"[a-z0-9_-]{2,32}", tenant_id):
            raise Denied("Tenant ID must be 2–32 lowercase characters.")
        if not 2 <= len(brand_name.strip()) <= 48:
            raise Denied("Brand name must be 2–48 characters.")
        if tier_required not in ("Basic", "Pro", "Premium", "Enterprise"):
            raise Denied("Invalid required tier.")
        if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", bot_username):
            raise Denied("Invalid bot username.")
        digest = self.token_digest(token)
        with self.l.atomic():
            if self.l.sql(
                "SELECT 1 FROM tenants WHERE token_digest=? AND tenant_id<>?",
                (digest, tenant_id),
            ).fetchone():
                raise Denied("Bot token is already assigned to another tenant.")
            self.l.sql(
                """INSERT INTO tenants
                   (tenant_id, owner_uid, brand_name, tier_required, enabled, token_digest,
                    bot_username, recipient_uid, footer, created_at)
                   VALUES(?,?,?,?,1,?,?,?,?,?)
                   ON CONFLICT(tenant_id) DO UPDATE SET
                   brand_name=excluded.brand_name, tier_required=excluded.tier_required,
                   token_digest=excluded.token_digest, bot_username=excluded.bot_username,
                   recipient_uid=excluded.recipient_uid, footer=excluded.footer""",
                (
                    tenant_id,
                    int(owner_uid),
                    brand_name.strip(),
                    tier_required,
                    digest,
                    bot_username,
                    int(recipient_uid),
                    footer.strip()[:120],
                    now(),
                ),
            )
        # Initialize isolated tenant storage and ledger
        store = self.tenant_store(tenant_id)
        store.conn.close()
        tl = self.tenant_ledger(tenant_id)
        tl.register(int(recipient_uid))
        tl.db.close()
        return self.get(tenant_id)

    def get(self, tenant_id):
        row = self.l.sql("SELECT * FROM tenants WHERE tenant_id=?", (tenant_id,)).fetchone()
        if not row:
            raise Denied("Unknown tenant.")
        return row

    def list_tenants(self, owner_uid=None):
        if owner_uid is not None:
            return self.l.sql(
                "SELECT * FROM tenants WHERE owner_uid=? ORDER BY created_at", (owner_uid,)
            ).fetchall()
        return self.l.sql("SELECT * FROM tenants ORDER BY created_at").fetchall()

    def set_enabled(self, tenant_id, enabled):
        self.get(tenant_id)
        self.l.sql("UPDATE tenants SET enabled=? WHERE tenant_id=?", (1 if enabled else 0, tenant_id))
        return self.get(tenant_id)

    def acquire_poller(self, tenant_id):
        row = self.get(tenant_id)
        if not row["enabled"]:
            raise Denied("Tenant is disabled.")
        if row["token_digest"] in self._active_token_digests:
            raise Denied("Duplicate polling blocked for this bot token.")
        self._active_token_digests.add(row["token_digest"])
        return True

    def release_poller(self, tenant_id):
        row = self.get(tenant_id)
        self._active_token_digests.discard(row["token_digest"])

    def record_sale(self, tenant_id, amount_minor, currency="USD_CENTS"):
        self.get(tenant_id)
        if amount_minor <= 0:
            raise Denied("Invalid sale amount.")
        self.l.sql(
            "UPDATE tenants SET sales_count=sales_count+1, sales_amount=sales_amount+?, sales_currency=? WHERE tenant_id=?",
            (int(amount_minor), currency, tenant_id),
        )

    def format_branded_alert(self, tenant_id, message):
        row = self.get(tenant_id)
        lines = [f"[{row['brand_name']}]", message]
        if row["footer"]:
            lines.append(row["footer"])
        return "\n".join(lines)

    def sales_report(self, tenant_id=None):
        if tenant_id:
            rows = [self.get(tenant_id)]
        else:
            rows = self.list_tenants()
        return [
            {
                "tenant_id": r["tenant_id"],
                "brand_name": r["brand_name"],
                "enabled": bool(r["enabled"]),
                "recipient_uid": r["recipient_uid"],
                "sales_count": r["sales_count"],
                "sales_amount": r["sales_amount"],
                "sales_currency": r["sales_currency"],
            }
            for r in rows
        ]
