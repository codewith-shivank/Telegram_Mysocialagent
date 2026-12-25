"""Subscription ledger on MongoDB: members, grants, referrals, queue, health.

MongoDB is the only active database (see docs/DESIGN.md). Atomicity comes
from single-document operations, unique indexes, and counters — never from
multi-document transactions — so the ledger is safe on a standalone server.
"""

import hashlib
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from datetime import UTC, datetime

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from i18n import normalize_lang

DAY = 86400
HOUR = 3600
TIERS = ("Basic", "Pro", "Premium")
FIELDS = "targets cases mib minutes priority whatsapp inr30 inr365 xtr30 xtr365".split()
DEFAULTS = [
    (5, 10, 25, 0, 0, 0, 0, 0, 0, 0),
    (30, 100, 250, 60, 0, 0, 199, 1990, 150, 1500),
    (100, 500, 1024, 15, 1, 1, 499, 4990, 375, 3750),
]
TRIAL_PLATFORMS = ("instagram", "tiktok", "facebook")
_TIER_RANK = {"Basic": 0, "Trial": 1, "Pro": 2, "Premium": 3}
_MEMBER_DEFAULTS = {
    "blocked": 0,
    "minutes": 0,
    "mute": 0,
    "wa": 0,
    "news": 0,
    "checks": 0,
    "lang": "en",
    "trial_granted": 0,
    "trial_bonus_sec": 0,
    "wa_verified": 0,
    "wa_number": "",
    "wa_pending_code": "",
    "wa_presence_optin": 0,
    "discord_enabled": 0,
    "discord_target": "",
    "alerts_master": 1,
    "alert_removed": 1,
    "alert_recovered": 1,
}


def now():
    return int(time.time())


def date(t):
    return datetime.fromtimestamp(t, UTC).strftime("%d %b %Y %H:%M UTC") if t else "—"


def enabled(name):
    return os.getenv(name, "").lower() == "true"


def trial_config():
    """Single source of truth for trial duration and watch allowance."""
    raw_days = os.getenv("TRIAL_DAYS")
    if raw_days is not None and raw_days.strip() != "":
        days = max(0, min(30, int(raw_days)))
    elif enabled("TRIAL_ENABLED") or os.getenv("PAYMENTS_MODE") == "test":
        days = 5
    else:
        days = 0
    raw_watches = os.getenv("TRIAL_WATCHES", "15")
    watches = max(0, min(100, int(raw_watches)))
    return days, watches, TRIAL_PLATFORMS


class Denied(ValueError):
    """Safe to show to the user."""


def _pub(doc):
    """Public copy of a stored document: drop ``_id``, keep natural mirrors."""
    if doc is None:
        return None
    out = dict(doc)
    out.pop("_id", None)
    return out


class Ledger:
    def __init__(self, db):
        self.db = db
        self.db_name = db.name
        self.plans_c = db["plans"]
        self.members_c = db["members"]
        self.grants_c = db["grants"]
        self.coupons_c = db["coupons"]
        self.tickets_c = db["tickets"]
        self.queue_c = db["queue"]
        self.events_c = db["events"]
        self.health_c = db["health"]
        self.quotas_c = db["auto_quotas"]
        self.referrals_c = db["referrals_ledger"]
        self.adjustments_c = db["referral_adjustments"]
        self.delivery_c = db["delivery_log"]
        self.tenants_c = db["tenants"]
        self.enterprise_c = db["enterprise_requests"]
        self.counters_c = db["counters"]
        self.members_c.create_index("invite", unique=True, sparse=True)
        self.grants_c.create_index("source", unique=True, sparse=True)
        self.grants_c.create_index([("uid", 1), ("stop", -1)])
        self.queue_c.create_index([("done", 1), ("due", 1), ("priority", -1)])
        self.queue_c.create_index("tag", unique=True, sparse=True)
        self.referrals_c.create_index("order_ref", unique=True)
        self.referrals_c.create_index("referrer_uid")
        self.delivery_c.create_index(
            [("event_key", 1), ("channel", 1), ("dest_hash", 1)], unique=True
        )
        self.tenants_c.create_index("token_digest", unique=True, sparse=True)
        db["dm_events"].create_index("_id", unique=True)
        db["wa_events"].create_index("_id", unique=True)
        for tier, values in zip(TIERS, DEFAULTS):
            self.plans_c.update_one(
                {"_id": tier},
                {"$setOnInsert": {"_id": tier, "tier": tier, **dict(zip(FIELDS, values))}},
                upsert=True,
            )
        for tier, max_w, unlimited, plats in (
            ("Basic", 0, 0, ""),
            ("Pro", 1, 0, ""),
            ("Premium", 1, 0, ""),
            ("Trial", 15, 0, "instagram,tiktok,facebook"),
        ):
            self.quotas_c.update_one(
                {"_id": tier},
                {
                    "$setOnInsert": {
                        "_id": tier,
                        "tier": tier,
                        "max_watches": max_w,
                        "unlimited": unlimited,
                        "allowed_platforms": plats,
                    }
                },
                upsert=True,
            )

    @contextmanager
    def atomic(self):
        """Compatibility shim: Mongo operations below are individually atomic
        (single-document updates, unique indexes, counters), so no
        multi-document transaction is needed or assumed."""
        yield

    def _next_id(self, name):
        doc = self.counters_c.find_one_and_update(
            {"_id": name}, {"$inc": {"seq": 1}}, upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return doc["seq"]

    def event(self, category, uid=None):
        self.events_c.insert_one({"at": now(), "category": category, "uid": uid})
        print(json.dumps(dict(time=now(), event=category)), flush=True)

    def member(self, uid):
        doc = self.members_c.find_one({"_id": int(uid)})
        if not doc:
            raise Denied("Unknown member.")
        return _pub(doc)

    def set_language(self, uid, lang):
        code = normalize_lang(lang)
        self.members_c.update_one({"_id": int(uid)}, {"$set": {"lang": code}})
        return code

    def update_member(self, uid, **fields):
        if fields:
            self.members_c.update_one({"_id": int(uid)}, {"$set": fields})

    def toggle_member_field(self, uid, field):
        current = self.member(uid).get(field, 0)
        new = 0 if current else 1
        self.members_c.update_one(
            {"_id": int(uid), field: current}, {"$set": {field: new}}
        )
        return new

    def increment_checks(self, uid):
        self.members_c.update_one({"_id": int(uid)}, {"$inc": {"checks": 1}})

    def list_member_uids(self, exclude=None):
        query = {"blocked": 0}
        if exclude is not None:
            query["_id"] = {"$ne": int(exclude)}
        return [d["_id"] for d in self.members_c.find(query, {"_id": 1})]

    def register(self, uid, payload=""):
        uid = int(uid)
        ref = None
        source = payload if payload in ("instagram", "reel", "qr", "dm", "group") else "direct"
        if payload.startswith("ref_"):
            row = self.members_c.find_one(
                {"invite": payload[4:], "blocked": 0, "_id": {"$ne": uid}}, {"_id": 1}
            )
            if row:
                ref, source = row["_id"], "referral"
        stamp = now()
        self.members_c.update_one(
            {"_id": uid},
            {
                "$setOnInsert": {
                    "_id": uid,
                    "uid": uid,
                    "joined": stamp,
                    "invite": secrets.token_urlsafe(12),
                    "ref": ref,
                    "source": source,
                    **_MEMBER_DEFAULTS,
                },
                "$set": {"seen": stamp},
                "$inc": {"requests": 1},
            },
            upsert=True,
        )
        return self.member(uid)

    def grant_trial_if_eligible(self, uid):
        """Grant one-time trial on first eligible /start. Returns (granted, stop_ts, bonus_hours)."""
        days, watches, _ = trial_config()
        if days <= 0 or watches <= 0:
            return False, 0, 0
        user = self.member(uid)
        if user["blocked"] or user["trial_granted"] or user["requests"] > 1:
            return False, 0, 0
        if self.grants_c.find_one({"uid": int(uid)}, {"_id": 1}):
            self.update_member(uid, trial_granted=1)
            return False, 0, 0
        start = now()
        bonus_sec = 6 * HOUR if (user.get("ref") and not user.get("trial_bonus_sec")) else 0
        claimed = self.members_c.find_one_and_update(
            {"_id": int(uid), "trial_granted": 0},
            {"$set": {"trial_granted": 1, "trial_bonus_sec": bonus_sec}},
        )
        if not claimed:
            return False, 0, 0
        stop = start + days * DAY + bonus_sec
        try:
            self.grants_c.insert_one(
                {
                    "id": self._next_id("grants"),
                    "uid": int(uid),
                    "tier": "Trial",
                    "start": start,
                    "stop": stop,
                    "source": f"trial:{uid}",
                    "void": 0,
                }
            )
        except DuplicateKeyError:
            return False, 0, 0
        self.event("trial_granted", uid)
        return True, stop, (6 if bonus_sec else 0)

    def apply_reference_quota_profile(self):
        """Configure reference comparison watch allowances in an isolated sandbox fixture."""
        for tier, values in (
            ("Basic", {"max_watches": 80, "unlimited": 0, "allowed_platforms": ""}),
            ("Pro", {"max_watches": 150, "unlimited": 0, "allowed_platforms": ""}),
            ("Premium", {"max_watches": 0, "unlimited": 1, "allowed_platforms": ""}),
        ):
            self.quotas_c.update_one(
                {"_id": tier},
                {"$set": values, "$setOnInsert": {"_id": tier, "tier": tier}},
                upsert=True,
            )

    def auto_quota(self, uid):
        """Return dict(tier, max_watches, unlimited, allowed_platforms) without accidental 0->unlimited."""
        current = self.active(uid)
        tier = current["tier"] if current else "Basic"
        row = self.quotas_c.find_one({"_id": tier})
        if not row:
            return {"tier": tier, "max_watches": 0, "unlimited": False, "allowed_platforms": set()}
        unlimited = bool(row["unlimited"])
        max_watches = max(0, int(row["max_watches"]))
        if tier == "Trial":
            _, trial_watches, trial_plats = trial_config()
            max_watches = trial_watches
            platforms = set(trial_plats)
        else:
            raw_p = (row.get("allowed_platforms") or "").strip()
            platforms = set(raw_p.split(",")) if raw_p else None
        return {
            "tier": tier,
            "max_watches": max_watches,
            "unlimited": unlimited,
            "allowed_platforms": platforms,
        }

    def auto_quota_row(self, tier):
        row = self.quotas_c.find_one({"_id": tier})
        return _pub(row) if row else None

    def plan(self, tier):
        row = self.plans_c.find_one({"_id": tier})
        if not row:
            raise Denied("Choose Basic, Pro or Premium.")
        return _pub(row)

    def all_plans(self):
        plans = [_pub(d) for d in self.plans_c.find({})]
        plans.sort(key=lambda p: TIERS.index(p["tier"]) if p["tier"] in TIERS else len(TIERS))
        return plans

    def configure(self, tier, values):
        self.plan(tier)
        if len(values) != len(FIELDS) or any(type(v) != int for v in values):
            raise Denied("Send ten whole numbers.")
        a, b, c, m, p, w, *prices = values
        if not (
            1 <= a <= 10000
            and 1 <= b <= 5000
            and 1 <= c <= 102400
            and (m == 0 or 15 <= m <= 1440)
            and p in (0, 1)
            and w in (0, 1)
            and (not w or m)
            and all(v == 0 if tier == "Basic" else 1 <= v <= 100000 for v in prices)
        ):
            raise Denied("Check limits, flags and prices. WhatsApp requires monitoring.")
        self.plans_c.update_one({"_id": tier}, {"$set": dict(zip(FIELDS, values))})
        self.event("plan_changed")

    def active(self, uid):
        stamp = now()
        candidates = list(
            self.grants_c.find(
                {"uid": int(uid), "void": 0, "start": {"$lte": stamp}, "stop": {"$gt": stamp}}
            )
        )
        if not candidates:
            return None
        candidates.sort(
            key=lambda g: (_TIER_RANK.get(g["tier"], 0), g["stop"]), reverse=True
        )
        return _pub(candidates[0])

    def list_grants(self, uid, *, only_active=False, limit=4):
        query = {"uid": int(uid), "void": 0}
        if only_active:
            query["stop"] = {"$gt": now()}
        rows = self.grants_c.find(query).sort("start", 1).limit(limit)
        return [_pub(d) for d in rows]

    def access(self, uid):
        current = self.active(uid)
        if not current:
            return self.plan("Basic")
        if current["tier"] == "Trial":
            # Trial keeps Basic manual/case limits while enabling Trial auto-watch quota.
            return self.plan("Basic")
        return self.plan(current["tier"])

    def grant(self, uid, tier, days, source):
        if tier not in TIERS[1:] or not 1 <= days <= 3660 or self.member(uid)["blocked"]:
            raise Denied("Invalid term, tier or restricted account.")
        # A lower tier waits for all paid time. Premium upgrades take effect now.
        query = {"uid": int(uid), "void": 0, "tier": {"$ne": "Trial"}}
        if tier != "Pro":
            query["tier"] = tier
        end_doc = self.grants_c.find(query, {"stop": 1}).sort("stop", -1).limit(1)
        end_row = next(iter(end_doc), None)
        end = end_row["stop"] if end_row else 0
        start = max(now(), end or 0)
        self.grants_c.insert_one(
            {
                "id": self._next_id("grants"),
                "uid": int(uid),
                "tier": tier,
                "start": start,
                "stop": start + days * DAY,
                "source": source,
                "void": 0,
            }
        )
        return start, start + days * DAY

    def credit_referral(self, referred_uid, order_ref, amount, currency):
        """Record 20% commission on a qualifying settled order (idempotent, integer minor units)."""
        user = self.member(referred_uid)
        referrer = user.get("ref")
        if not referrer or referrer == referred_uid or amount <= 0:
            return 0
        if self.member(referrer)["blocked"]:
            return 0
        commission = (int(amount) * 2000) // 10000  # 20% floor rounding to minor unit
        if commission <= 0:
            return 0
        try:
            inserted = self.referrals_c.insert_one(
                {
                    "referrer_uid": referrer,
                    "referred_uid": int(referred_uid),
                    "order_ref": order_ref,
                    "currency": currency,
                    "gross_amount": int(amount),
                    "rate_bps": 2000,
                    "commission_amount": commission,
                    "status": "credited",
                    "created_at": now(),
                }
            )
        except DuplicateKeyError:
            return 0
        self.adjustments_c.insert_one(
            {
                "ledger_id": str(inserted.inserted_id),
                "referrer_uid": referrer,
                "currency": currency,
                "delta_amount": commission,
                "reason": f"commission:{order_ref}",
                "created_at": now(),
            }
        )
        return commission

    def reverse_referral(self, order_ref):
        """Reverse referral commission when an order is refunded."""
        row = self.referrals_c.find_one_and_update(
            {"order_ref": order_ref, "status": "credited"},
            {"$set": {"status": "reversed"}},
        )
        if not row:
            return False
        self.adjustments_c.insert_one(
            {
                "ledger_id": str(row["_id"]),
                "referrer_uid": row["referrer_uid"],
                "currency": row["currency"],
                "delta_amount": -row["commission_amount"],
                "reason": f"refund_reversal:{order_ref}",
                "created_at": now(),
            }
        )
        return True

    def referral_stats(self, uid):
        joined = self.members_c.count_documents({"ref": int(uid)})
        by_currency = {}
        for row in self.referrals_c.find({"referrer_uid": int(uid)}):
            agg = by_currency.setdefault(
                row["currency"], {"currency": row["currency"], "net": 0, "reversed": 0, "orders": 0}
            )
            if row["status"] == "credited":
                agg["net"] += row["commission_amount"]
            else:
                agg["reversed"] += row["commission_amount"]
            agg["orders"] += 1
        adjustments = [
            _pub(d)
            for d in self.adjustments_c.find({"referrer_uid": int(uid)})
            .sort("_id", -1)
            .limit(10)
        ]
        return {"joined": joined, "earnings": list(by_currency.values()), "adjustments": adjustments}

    def record_delivery(self, event_key, uid, channel, dest, status, *, provider_ref="", error_code=""):
        """Deduplicated delivery attempt & outcome log without exposing raw destination."""
        dest_str = str(dest or "")
        dest_hash = hashlib.sha256(dest_str.encode()).hexdigest()[:24]
        masked = ("••••" + dest_str[-4:]) if len(dest_str) >= 4 else "••••"
        update = {
            "$set": {
                "uid": int(uid),
                "dest_masked": masked,
                "status": status,
                "error_code": error_code,
                "updated_at": now(),
            },
            "$setOnInsert": {
                "event_key": event_key,
                "channel": channel,
                "dest_hash": dest_hash,
                "attempts": 0,
                "provider_ref": provider_ref or "",
            },
            "$inc": {"attempts": 1},
        }
        if provider_ref:
            update["$set"]["provider_ref"] = provider_ref
        self.delivery_c.update_one(
            {"event_key": event_key, "channel": channel, "dest_hash": dest_hash},
            update,
            upsert=True,
        )

    def recent_deliveries(self, uid, limit=5):
        rows = (
            self.delivery_c.find({"uid": int(uid)})
            .sort("updated_at", -1)
            .limit(limit)
        )
        return [_pub(d) for d in rows]

    def coupon(self, code, tier, days, uses, valid):
        if not (
            re.fullmatch("[A-Z0-9_-]{4,32}", code)
            and tier in TIERS[1:]
            and 1 <= days <= 365
            and 1 <= valid <= 365
            and 1 <= uses <= 100000
        ):
            raise Denied("Invalid coupon settings.")
        try:
            self.coupons_c.insert_one(
                {
                    "_id": code,
                    "code": code,
                    "tier": tier,
                    "days": days,
                    "remaining": uses,
                    "expires": now() + valid * DAY,
                    "created": now(),
                }
            )
        except DuplicateKeyError:
            raise Denied("Code already exists.") from None

    def redeem(self, uid, code):
        code = code.strip().upper()
        row = self.coupons_c.find_one(
            {"_id": code, "remaining": {"$gt": 0}, "expires": {"$gt": now()}}
        )
        source = f"coupon:{code}:{uid}"
        if (
            not row
            or self.grants_c.find_one({"source": source}, {"_id": 1})
            or self.member(uid)["blocked"]
        ):
            raise Denied("Invalid, expired or already used code.")
        claimed = self.coupons_c.find_one_and_update(
            {"_id": code, "remaining": {"$gt": 0}, "expires": {"$gt": now()}},
            {"$inc": {"remaining": -1}},
            return_document=ReturnDocument.BEFORE,
        )
        if not claimed:
            raise Denied("Invalid, expired or already used code.")
        return claimed["tier"], *self.grant(uid, claimed["tier"], claimed["days"], source)

    def enqueue(self, uid, body, kind="notice", tag=None):
        queue_id = self._next_id("queue")
        doc = {
            "_id": queue_id,
            "id": queue_id,
            "uid": int(uid),
            "body": body,
            "kind": kind,
            "priority": self.access(uid)["priority"],
            "due": now(),
            "attempts": 0,
            "done": 0,
        }
        if tag is not None:
            doc["tag"] = tag
            self.queue_c.update_one(
                {"tag": tag}, {"$setOnInsert": doc}, upsert=True
            )
        else:
            self.queue_c.insert_one(doc)

    def next_queue_item(self):
        doc = self.queue_c.find_one(
            {"done": 0, "due": {"$lte": now()}},
            sort=[("priority", -1), ("_id", 1)],
        )
        if not doc:
            return None
        out = _pub(doc)
        out["id"] = str(doc["_id"])
        return out

    def finish_queue_item(self, item_id, done, due):
        self.queue_c.update_one(
            {"_id": int(item_id)},
            {"$set": {"done": done, "due": due}, "$inc": {"attempts": 1}},
        )

    def prune_events(self, before_ts):
        self.events_c.delete_many({"at": {"$lt": before_ts}})

    def prune_queue(self, before_ts):
        self.queue_c.delete_many({"done": {"$in": [1, 2]}, "due": {"$lt": before_ts}})

    def reminders(self):
        stamp = now()
        rows = list(
            self.grants_c.find(
                {
                    "void": 0,
                    "start": {"$lte": stamp},
                    "stop": {"$gte": stamp - DAY, "$lte": stamp + 3 * DAY},
                }
            )
        )
        for row in rows:
            later = self.grants_c.find_one(
                {
                    "uid": row["uid"],
                    "void": 0,
                    "_id": {"$ne": row["_id"]},
                    "start": {"$lte": row["stop"]},
                    "stop": {"$gt": row["stop"]},
                },
                {"_id": 1},
            )
            if later:
                continue
            expired = row["stop"] <= stamp
            verb = "ended" if expired else "ends"
            self.enqueue(
                row["uid"],
                f"{row['tier']} {verb} {date(row['stop'])}. View access in /plans.",
                "renew",
                f"{verb}:{row.get('id')}",
            )

    def set_health(self, name):
        self.health_c.update_one(
            {"_id": name}, {"$set": {"name": name, "at": now()}}, upsert=True
        )

    def health_at(self, name):
        row = self.health_c.find_one({"_id": name})
        return row["at"] if row else None

    def health_recent_count(self, names, since_ts):
        return self.health_c.count_documents(
            {"_id": {"$in": list(names)}, "at": {"$gt": since_ts}}
        )

    def mark_once(self, collection, digest):
        """Insert-if-absent for replay windows (portal dm/wa event digests)."""
        coll = self.db[collection]
        try:
            coll.insert_one({"_id": digest, "at": now()})
            return True
        except DuplicateKeyError:
            return False

    def prune_once(self, collection, before_ts):
        self.db[collection].delete_many({"at": {"$lt": before_ts}})

    def add_ticket(self, uid, body):
        ticket_id = self._next_id("tickets")
        self.tickets_c.insert_one(
            {
                "_id": ticket_id,
                "id": ticket_id,
                "uid": int(uid),
                "body": body,
                "created": now(),
                "answer": None,
            }
        )
        return ticket_id

    def list_tickets(self, limit=25):
        return [_pub(d) for d in self.tickets_c.find({}).sort("_id", -1).limit(limit)]

    def answer_ticket(self, ticket_id, answer):
        self.tickets_c.update_one({"_id": int(ticket_id)}, {"$set": {"answer": answer}})

    # -- admin reporting --
    def admin_stats(self):
        """(members, active_24h, requests, checks) across the member base."""
        cutoff = now() - DAY
        members_count = active = requests = checks = 0
        for doc in self.members_c.find({}, {"seen": 1, "requests": 1, "checks": 1}):
            members_count += 1
            if (doc.get("seen") or 0) > cutoff:
                active += 1
            requests += doc.get("requests") or 0
            checks += doc.get("checks") or 0
        return members_count, active, requests, checks

    def tier_counts(self):
        counts = {}
        for doc in self.members_c.find({}, {"_id": 1}):
            current = self.active(doc["_id"])
            tier = (
                current["tier"]
                if current and current["tier"] in TIERS
                else "Basic"
            )
            counts[tier] = counts.get(tier, 0) + 1
        return counts

    def queue_counts(self):
        return (
            self.queue_c.count_documents({"done": 0}),
            self.queue_c.count_documents({"done": -1}),
        )

    def health_rows(self):
        return [(d["name"], d["at"]) for d in self.health_c.find({}).sort("name", 1)]

    def review_queue(self, limit=8):
        rows = (
            self.queue_c.find({"done": -1})
            .sort("_id", 1)
            .limit(limit)
        )
        return [_pub(d) for d in rows]

    def resolve_queue_review(self, qid, retry):
        if retry:
            result = self.queue_c.update_one(
                {"_id": int(qid), "done": -1},
                {"$set": {"done": 0, "attempts": 0, "due": now()}},
            )
        else:
            result = self.queue_c.update_one(
                {"_id": int(qid), "done": -1}, {"$set": {"done": 2}}
            )
        return bool(result.matched_count)

    def admin_users(self, offset=0, limit=9):
        rows = (
            self.members_c.find({}, {"uid": 1, "blocked": 1, "seen": 1})
            .sort("seen", -1)
            .skip(offset)
            .limit(limit)
        )
        return [(d["uid"], d["blocked"], d["seen"]) for d in rows]

    def unanswered_tickets(self, offset=0, limit=9):
        rows = (
            self.tickets_c.find({"answer": None})
            .sort("_id", 1)
            .skip(offset)
            .limit(limit)
        )
        return [(d["id"], d["uid"], d["body"]) for d in rows]

    def recent_coupons(self, offset=0, limit=9):
        rows = (
            self.coupons_c.find({})
            .sort([("created", -1), ("_id", -1)])
            .skip(offset)
            .limit(limit)
        )
        return [(d["code"], d["tier"], d["remaining"], d["expires"]) for d in rows]

    def referral_sources(self, offset=0, limit=9):
        groups = {}
        for doc in self.members_c.find({}, {"source": 1, "ref": 1}):
            key = (doc.get("source"), doc.get("ref"))
            groups[key] = groups.get(key, 0) + 1
        ordered = sorted(groups.items(), key=lambda kv: kv[1], reverse=True)
        return [
            (source, ref, count) for (source, ref), count in ordered[offset : offset + limit]
        ]

    def recent_events(self, offset=0, limit=9):
        rows = self.events_c.find({}).sort("_id", -1).skip(offset).limit(limit)
        return [
            (
                d["category"],
                d.get("uid"),
                datetime.fromtimestamp(d["at"], UTC).strftime("%Y-%m-%d %H:%M:%S"),
            )
            for d in rows
        ]

    def ticket_body(self, ticket_id):
        doc = self.tickets_c.find_one({"_id": int(ticket_id)}, {"body": 1})
        if not doc:
            raise Denied("Ticket unavailable.")
        return doc["body"]

    def answer_ticket_once(self, ticket_id, answer):
        """Answer only if still unanswered; returns recipient uid or None."""
        doc = self.tickets_c.find_one_and_update(
            {"_id": int(ticket_id), "answer": None}, {"$set": {"answer": answer}}
        )
        return doc["uid"] if doc else None

    def revoke_grants(self, uid):
        self.grants_c.update_many(
            {"uid": int(uid)}, {"$set": {"void": 1}}
        )

    def disable_coupon(self, code):
        self.coupons_c.update_one(
            {"_id": code.upper()}, {"$set": {"remaining": 0}}
        )

    def broadcast_recipients(self):
        return [
            d["_id"]
            for d in self.members_c.find(
                {"news": 1, "blocked": 0}, {"_id": 1}
            )
        ]

    def usage(self, ui):
        targets, cases, evidence_count = ui.store.counts()
        size = 0
        if ui.store.root.is_dir():
            for f in ui.store.root.glob("*/*"):
                try:
                    if f.is_file():
                        size += f.stat().st_size
                except OSError:
                    continue
        return targets, cases, size

    def check(self, ui, kind, value=None):
        if ui.allow_meta:
            return
        plan = self.access(ui.admin)
        monitors, cases, evidence_count = ui.store.counts()
        if kind == "targets":
            username = value.strip().lstrip("@").lower()
            if ui.store.monitor_exists(username):
                return
            used = monitors
        elif kind == "cases":
            used = cases
        elif kind == "mib":
            used = self.usage(ui)[2] + value
            if evidence_count >= 5000:
                raise Denied("Attachment count limit reached. Contact /help.")
        else:
            raise ValueError("Unknown quota")
        exceeded = used > plan["mib"] * 1048576 if kind == "mib" else used >= plan[kind]
        if exceeded:
            raise Denied(
                f"{plan['tier']} limit reached for {kind}. Existing records remain available. See /plans."
            )
