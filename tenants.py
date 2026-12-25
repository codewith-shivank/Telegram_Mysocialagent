"""Isolated Custom Bot & Enterprise multi-tenant registry, branding, sales, and poller locks.

Each tenant gets its own MongoDB database (``<base>__t_<tenant_id>``) holding
its workspace and ledger collections, so tenant data never mixes with the
main bot's. Evidence files stay under the tenant's folder on disk.
"""

import hashlib
import re
from pathlib import Path

from evidence_store import Store
from membership import Denied, Ledger, now
from mongo_db import tenant_database_name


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

    def tenant_db(self, tenant_id):
        return self.l.db.client[tenant_database_name(self.l.db_name, tenant_id)]

    def tenant_store(self, tenant_id):
        if not re.fullmatch(r"[a-z0-9_-]{2,32}", tenant_id):
            raise Denied("Invalid tenant ID.")
        root = self.base / tenant_id
        return Store(self.tenant_db(tenant_id), "main", root / "evidence")

    def tenant_ledger(self, tenant_id):
        if not re.fullmatch(r"[a-z0-9_-]{2,32}", tenant_id):
            raise Denied("Invalid tenant ID.")
        return Ledger(self.tenant_db(tenant_id))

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
        if self.l.tenants_c.find_one(
            {"token_digest": digest, "_id": {"$ne": tenant_id}}, {"_id": 1}
        ):
            raise Denied("Bot token is already assigned to another tenant.")
        self.l.tenants_c.update_one(
            {"_id": tenant_id},
            {
                "$set": {
                    "brand_name": brand_name.strip(),
                    "tier_required": tier_required,
                    "token_digest": digest,
                    "bot_username": bot_username,
                    "recipient_uid": int(recipient_uid),
                    "footer": footer.strip()[:120],
                },
                "$setOnInsert": {
                    "_id": tenant_id,
                    "tenant_id": tenant_id,
                    "owner_uid": int(owner_uid),
                    "enabled": 1,
                    "sales_count": 0,
                    "sales_amount": 0,
                    "sales_currency": "USD_CENTS",
                    "created_at": now(),
                },
            },
            upsert=True,
        )
        # Initialize isolated tenant storage and ledger
        self.tenant_store(tenant_id)
        self.tenant_ledger(tenant_id).register(int(recipient_uid))
        return self.get(tenant_id)

    def get(self, tenant_id):
        row = self.l.tenants_c.find_one({"_id": tenant_id})
        if not row:
            raise Denied("Unknown tenant.")
        out = dict(row)
        out.pop("_id", None)
        return out

    def list_tenants(self, owner_uid=None):
        query = {}
        if owner_uid is not None:
            query["owner_uid"] = int(owner_uid)
        rows = self.l.tenants_c.find(query).sort("created_at", 1)
        result = []
        for row in rows:
            out = dict(row)
            out.pop("_id", None)
            result.append(out)
        return result

    def set_enabled(self, tenant_id, enabled):
        self.get(tenant_id)
        self.l.tenants_c.update_one(
            {"_id": tenant_id}, {"$set": {"enabled": 1 if enabled else 0}}
        )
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
        self.l.tenants_c.update_one(
            {"_id": tenant_id},
            {
                "$inc": {"sales_count": 1, "sales_amount": int(amount_minor)},
                "$set": {"sales_currency": currency},
            },
        )

    def sales_report(self, tenant_id=None, owner_uid=None):
        if tenant_id:
            rows = [self.get(tenant_id)]
            if owner_uid is not None and rows[0]["owner_uid"] != owner_uid:
                raise Denied("Tenant access denied.")
        else:
            rows = self.list_tenants(owner_uid)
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
