"""Single-host subscription ledger with versioned migrations, trials, referrals, and delivery logs."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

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


class Ledger:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.folder / "members.db", isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.sql = self.db.execute
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS plans(
            tier TEXT PRIMARY KEY, targets INTEGER, cases INTEGER, mib INTEGER,
            minutes INTEGER, priority INTEGER, whatsapp INTEGER,
            inr30 INTEGER, inr365 INTEGER, xtr30 INTEGER, xtr365 INTEGER);
        CREATE TABLE IF NOT EXISTS members(
            uid INTEGER PRIMARY KEY, joined INTEGER, seen INTEGER, invite TEXT UNIQUE,
            ref INTEGER REFERENCES members, source TEXT, blocked INTEGER DEFAULT 0,
            minutes INTEGER DEFAULT 0, mute INTEGER DEFAULT 0, wa INTEGER DEFAULT 0,
            news INTEGER DEFAULT 0, requests INTEGER DEFAULT 0, checks INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS referrals ON members(ref);
        CREATE TABLE IF NOT EXISTS grants(
            id INTEGER PRIMARY KEY, uid INTEGER REFERENCES members,
            tier TEXT, start INTEGER, stop INTEGER, source TEXT UNIQUE, void INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS current_grants ON grants(uid,stop);
        CREATE TABLE IF NOT EXISTS coupons(
            code TEXT PRIMARY KEY, tier TEXT, days INTEGER, remaining INTEGER, expires INTEGER);
        CREATE TABLE IF NOT EXISTS tickets(
            id INTEGER PRIMARY KEY, uid INTEGER REFERENCES members, body TEXT, created INTEGER,
            answer TEXT);
        CREATE TABLE IF NOT EXISTS queue(
            id INTEGER PRIMARY KEY, uid INTEGER, body TEXT, kind TEXT, priority INTEGER,
            due INTEGER, attempts INTEGER DEFAULT 0, tag TEXT UNIQUE, done INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS pending ON queue(done, due);
        CREATE TABLE IF NOT EXISTS events(at INTEGER, category TEXT, uid INTEGER);
        CREATE TABLE IF NOT EXISTS health(name TEXT PRIMARY KEY, at INTEGER);
        """)
        self.db.executemany(
            "INSERT OR IGNORE INTO plans VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(tier, *v) for tier, v in zip(TIERS, DEFAULTS)],
        )
        self._migrate()

    def _migrate(self):
        """Versioned, repeatable migrations for members.db preserving all existing rows."""
        self.sql(
            """CREATE TABLE IF NOT EXISTS schema_migrations(
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at INTEGER NOT NULL
            )"""
        )
        applied = {r[0] for r in self.sql("SELECT version FROM schema_migrations")}
        ts = now()
        if 1 not in applied:
            cols = {r[1] for r in self.sql("PRAGMA table_info(members)")}
            additions = [
                ("lang", "TEXT NOT NULL DEFAULT 'en'"),
                ("trial_granted", "INTEGER NOT NULL DEFAULT 0"),
                ("trial_bonus_sec", "INTEGER NOT NULL DEFAULT 0"),
                ("wa_verified", "INTEGER NOT NULL DEFAULT 0"),
                ("wa_number", "TEXT NOT NULL DEFAULT ''"),
                ("wa_pending_code", "TEXT NOT NULL DEFAULT ''"),
                ("wa_presence_optin", "INTEGER NOT NULL DEFAULT 0"),
                ("discord_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("discord_target", "TEXT NOT NULL DEFAULT ''"),
                ("alerts_master", "INTEGER NOT NULL DEFAULT 1"),
                ("alert_removed", "INTEGER NOT NULL DEFAULT 1"),
                ("alert_recovered", "INTEGER NOT NULL DEFAULT 1"),
            ]
            with self.atomic():
                for col, decl in additions:
                    if col not in cols:
                        self.sql(f"ALTER TABLE members ADD COLUMN {col} {decl}")
                self.sql(
                    """CREATE TABLE IF NOT EXISTS auto_quotas(
                        tier TEXT PRIMARY KEY,
                        max_watches INTEGER NOT NULL,
                        unlimited INTEGER NOT NULL DEFAULT 0,
                        allowed_platforms TEXT NOT NULL DEFAULT ''
                    )"""
                )
                self.db.executemany(
                    "INSERT OR IGNORE INTO auto_quotas VALUES(?,?,?,?)",
                    [
                        ("Basic", 0, 0, ""),
                        ("Pro", 1, 0, ""),
                        ("Premium", 1, 0, ""),
                        ("Trial", 15, 0, "instagram,tiktok,facebook"),
                    ],
                )
                self.sql(
                    """CREATE TABLE IF NOT EXISTS referrals_ledger(
                        id INTEGER PRIMARY KEY,
                        referrer_uid INTEGER NOT NULL REFERENCES members,
                        referred_uid INTEGER NOT NULL REFERENCES members,
                        order_ref TEXT NOT NULL,
                        currency TEXT NOT NULL,
                        gross_amount INTEGER NOT NULL,
                        rate_bps INTEGER NOT NULL DEFAULT 2000,
                        commission_amount INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        created_at INTEGER NOT NULL,
                        UNIQUE(order_ref)
                    )"""
                )
                self.sql(
                    """CREATE TABLE IF NOT EXISTS referral_adjustments(
                        id INTEGER PRIMARY KEY,
                        ledger_id INTEGER REFERENCES referrals_ledger(id),
                        referrer_uid INTEGER NOT NULL,
                        currency TEXT NOT NULL,
                        delta_amount INTEGER NOT NULL,
                        reason TEXT NOT NULL,
                        created_at INTEGER NOT NULL
                    )"""
                )
                self.sql(
                    """CREATE TABLE IF NOT EXISTS delivery_log(
                        id INTEGER PRIMARY KEY,
                        event_key TEXT NOT NULL,
                        uid INTEGER NOT NULL,
                        channel TEXT NOT NULL,
                        dest_hash TEXT NOT NULL,
                        dest_masked TEXT NOT NULL,
                        status TEXT NOT NULL,
                        attempts INTEGER NOT NULL DEFAULT 0,
                        provider_ref TEXT NOT NULL DEFAULT '',
                        error_code TEXT NOT NULL DEFAULT '',
                        updated_at INTEGER NOT NULL,
                        UNIQUE(event_key, channel, dest_hash)
                    )"""
                )
                self.sql("INSERT OR IGNORE INTO schema_migrations VALUES(1, 'ledger_v1', ?)", (ts,))
                self.sql("PRAGMA user_version=1")
        if 2 not in applied:
            with self.atomic():
                self.sql(
                    """CREATE TABLE IF NOT EXISTS tenants(
                        tenant_id TEXT PRIMARY KEY,
                        owner_uid INTEGER NOT NULL,
                        brand_name TEXT NOT NULL,
                        tier_required TEXT NOT NULL,
                        enabled INTEGER NOT NULL DEFAULT 1,
                        token_digest TEXT NOT NULL UNIQUE,
                        bot_username TEXT NOT NULL,
                        recipient_uid INTEGER NOT NULL,
                        footer TEXT NOT NULL DEFAULT '',
                        sales_count INTEGER NOT NULL DEFAULT 0,
                        sales_amount INTEGER NOT NULL DEFAULT 0,
                        sales_currency TEXT NOT NULL DEFAULT 'USD_CENTS',
                        created_at INTEGER NOT NULL
                    )"""
                )
                self.sql(
                    """CREATE TABLE IF NOT EXISTS enterprise_requests(
                        id INTEGER PRIMARY KEY,
                        uid INTEGER NOT NULL REFERENCES members,
                        kind TEXT NOT NULL,
                        brand_name TEXT NOT NULL,
                        note TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'pending',
                        created_at INTEGER NOT NULL
                    )"""
                )
                self.sql("INSERT OR IGNORE INTO schema_migrations VALUES(2, 'ledger_v2_tenants', ?)", (ts,))
                self.sql("PRAGMA user_version=2")

    @contextmanager
    def atomic(self):
        self.sql("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def event(self, category, uid=None):
        self.sql("INSERT INTO events VALUES(?,?,?)", (now(), category, uid))
        print(json.dumps(dict(time=now(), event=category)), flush=True)

    def member(self, uid):
        row = self.sql("SELECT * FROM members WHERE uid=?", (uid,)).fetchone()
        if not row:
            raise Denied("Unknown member.")
        return row

    def set_language(self, uid, lang):
        code = normalize_lang(lang)
        self.sql("UPDATE members SET lang=? WHERE uid=?", (code, uid))
        return code

    def register(self, uid, payload=""):
        ref = None
        source = payload if payload in ("instagram", "reel", "qr", "dm", "group") else "direct"
        if payload.startswith("ref_"):
            row = self.sql(
                "SELECT uid FROM members WHERE invite=? AND blocked=0 AND uid<>?",
                (payload[4:], uid),
            ).fetchone()
            if row:
                ref, source = row[0], "referral"
        self.sql(
            """INSERT INTO members(uid,joined,seen,invite,ref,source,requests)
                    VALUES(?,?,?,?,?,?,1) ON CONFLICT(uid) DO UPDATE SET
                    seen=excluded.seen,requests=requests+1""",
            (uid, now(), now(), secrets.token_urlsafe(12), ref, source),
        )
        return self.member(uid)

    def grant_trial_if_eligible(self, uid):
        """Grant one-time trial on first eligible /start. Returns (granted, stop_ts, bonus_hours)."""
        days, watches, _ = trial_config()
        if days <= 0 or watches <= 0:
            return False, 0, 0
        with self.atomic():
            user = self.member(uid)
            if user["blocked"] or user["trial_granted"] or user["requests"] > 1:
                return False, 0, 0
            if self.sql("SELECT 1 FROM grants WHERE uid=?", (uid,)).fetchone():
                self.sql("UPDATE members SET trial_granted=1 WHERE uid=?", (uid,))
                return False, 0, 0
            start = now()
            bonus_sec = 6 * HOUR if (user["ref"] and not user["trial_bonus_sec"]) else 0
            stop = start + days * DAY + bonus_sec
            self.sql(
                "UPDATE members SET trial_granted=1, trial_bonus_sec=? WHERE uid=?",
                (bonus_sec, uid),
            )
            self.sql(
                "INSERT INTO grants(uid,tier,start,stop,source) VALUES(?,?,?,?,?)",
                (uid, "Trial", start, stop, f"trial:{uid}"),
            )
            self.event("trial_granted", uid)
            return True, stop, (6 if bonus_sec else 0)

    def apply_reference_quota_profile(self):
        """Configure reference comparison watch allowances in an isolated sandbox fixture."""
        with self.atomic():
            self.sql("INSERT OR REPLACE INTO auto_quotas VALUES('Basic', 80, 0, '')")
            self.sql("INSERT OR REPLACE INTO auto_quotas VALUES('Pro', 150, 0, '')")
            self.sql("INSERT OR REPLACE INTO auto_quotas VALUES('Premium', 0, 1, '')")

    def auto_quota(self, uid):
        """Return dict(tier, max_watches, unlimited, allowed_platforms) without accidental 0->unlimited."""
        current = self.active(uid)
        tier = current["tier"] if current else "Basic"
        row = self.sql("SELECT * FROM auto_quotas WHERE tier=?", (tier,)).fetchone()
        if not row:
            return {"tier": tier, "max_watches": 0, "unlimited": False, "allowed_platforms": set()}
        unlimited = bool(row["unlimited"])
        max_watches = max(0, int(row["max_watches"]))
        if tier == "Trial":
            _, trial_watches, trial_plats = trial_config()
            max_watches = trial_watches
            platforms = set(trial_plats)
        else:
            raw_p = (row["allowed_platforms"] or "").strip()
            platforms = set(raw_p.split(",")) if raw_p else None
        return {
            "tier": tier,
            "max_watches": max_watches,
            "unlimited": unlimited,
            "allowed_platforms": platforms,
        }

    def plan(self, tier):
        row = self.sql("SELECT * FROM plans WHERE tier=?", (tier,)).fetchone()
        if not row:
            raise Denied("Choose Basic, Pro or Premium.")
        return row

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
        self.sql(
            "UPDATE plans SET " + ",".join(k + "=?" for k in FIELDS) + " WHERE tier=?",
            (*values, tier),
        )
        self.event("plan_changed")

    def active(self, uid):
        return self.sql(
            """SELECT * FROM grants WHERE uid=? AND void=0 AND start<=? AND stop>?
             ORDER BY tier='Premium' DESC, tier='Pro' DESC, stop DESC LIMIT 1""",
            (uid, now(), now()),
        ).fetchone()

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
        end = self.sql(
            """SELECT max(stop) FROM grants WHERE uid=? AND void=0
                        AND (tier=? OR ?='Pro') AND tier<>'Trial'""",
            (uid, tier, tier),
        ).fetchone()[0]
        start = max(now(), end or 0)
        self.sql(
            "INSERT INTO grants(uid,tier,start,stop,source) VALUES(?,?,?,?,?)",
            (uid, tier, start, start + days * DAY, source),
        )
        return start, start + days * DAY

    def credit_referral(self, referred_uid, order_ref, amount, currency):
        """Record 20% commission on a qualifying settled order (idempotent, integer minor units)."""
        user = self.member(referred_uid)
        referrer = user["ref"]
        if not referrer or referrer == referred_uid or amount <= 0:
            return 0
        if self.member(referrer)["blocked"]:
            return 0
        commission = (int(amount) * 2000) // 10000  # 20% floor rounding to minor unit
        if commission <= 0:
            return 0
        cur = self.sql(
            """INSERT OR IGNORE INTO referrals_ledger
               (referrer_uid, referred_uid, order_ref, currency, gross_amount, rate_bps, commission_amount, status, created_at)
               VALUES(?,?,?,?,?,2000,?,'credited',?)""",
            (referrer, referred_uid, order_ref, currency, int(amount), commission, now()),
        )
        if cur.rowcount:
            lid = cur.lastrowid
            self.sql(
                "INSERT INTO referral_adjustments(ledger_id, referrer_uid, currency, delta_amount, reason, created_at) VALUES(?,?,?,?,?,?)",
                (lid, referrer, currency, commission, f"commission:{order_ref}", now()),
            )
            return commission
        return 0

    def reverse_referral(self, order_ref):
        """Reverse referral commission when an order is refunded."""
        row = self.sql(
            "SELECT * FROM referrals_ledger WHERE order_ref=? AND status='credited'", (order_ref,)
        ).fetchone()
        if not row:
            return False
        updated = self.sql(
            "UPDATE referrals_ledger SET status='reversed' WHERE id=? AND status='credited'",
            (row["id"],),
        ).rowcount
        if updated:
            self.sql(
                "INSERT INTO referral_adjustments(ledger_id, referrer_uid, currency, delta_amount, reason, created_at) VALUES(?,?,?,?,?,?)",
                (
                    row["id"],
                    row["referrer_uid"],
                    row["currency"],
                    -row["commission_amount"],
                    f"refund_reversal:{order_ref}",
                    now(),
                ),
            )
            return True
        return False

    def referral_stats(self, uid):
        joined = self.sql("SELECT count(*) FROM members WHERE ref=?", (uid,)).fetchone()[0]
        by_currency = self.sql(
            """SELECT currency,
               sum(CASE WHEN status='credited' THEN commission_amount ELSE 0 END) AS net,
               sum(CASE WHEN status='reversed' THEN commission_amount ELSE 0 END) AS reversed,
               count(*) AS orders
               FROM referrals_ledger WHERE referrer_uid=? GROUP BY currency""",
            (uid,),
        ).fetchall()
        adjustments = self.sql(
            "SELECT currency, delta_amount, reason, created_at FROM referral_adjustments WHERE referrer_uid=? ORDER BY id DESC LIMIT 10",
            (uid,),
        ).fetchall()
        return {"joined": joined, "earnings": [dict(r) for r in by_currency], "adjustments": [dict(r) for r in adjustments]}

    def record_delivery(self, event_key, uid, channel, dest, status, *, provider_ref="", error_code=""):
        """Deduplicated delivery attempt & outcome log without exposing raw destination."""
        dest_str = str(dest or "")
        dest_hash = hashlib.sha256(dest_str.encode()).hexdigest()[:24]
        masked = ("••••" + dest_str[-4:]) if len(dest_str) >= 4 else "••••"
        self.sql(
            """INSERT INTO delivery_log(event_key, uid, channel, dest_hash, dest_masked, status, attempts, provider_ref, error_code, updated_at)
               VALUES(?,?,?,?,?,?,1,?,?,?)
               ON CONFLICT(event_key, channel, dest_hash) DO UPDATE SET
               status=excluded.status, attempts=attempts+1,
               provider_ref=CASE WHEN excluded.provider_ref<>'' THEN excluded.provider_ref ELSE provider_ref END,
               error_code=excluded.error_code, updated_at=excluded.updated_at""",
            (event_key, uid, channel, dest_hash, masked, status, provider_ref, error_code, now()),
        )

    def coupon(self, code, tier, days, uses, valid):
        if not (
            re.fullmatch("[A-Z0-9_-]{4,32}", code)
            and tier in TIERS[1:]
            and 1 <= days <= 365
            and 1 <= valid <= 365
            and 1 <= uses <= 100000
        ):
            raise Denied("Invalid coupon settings.")
        if not self.sql(
            "INSERT OR IGNORE INTO coupons VALUES(?,?,?,?,?)",
            (code, tier, days, uses, now() + valid * DAY),
        ).rowcount:
            raise Denied("Code already exists.")

    def redeem(self, uid, code):
        code = code.strip().upper()
        with self.atomic():
            row = self.sql(
                "SELECT * FROM coupons WHERE code=? AND remaining>0 AND expires>?", (code, now())
            ).fetchone()
            source = f"coupon:{code}:{uid}"
            if not row or self.sql("SELECT 1 FROM grants WHERE source=?", (source,)).fetchone():
                raise Denied("Invalid, expired or already used code.")
            self.sql("UPDATE coupons SET remaining=remaining-1 WHERE code=?", (code,))
            return row["tier"], *self.grant(uid, row["tier"], row["days"], source)

    def enqueue(self, uid, body, kind="notice", tag=None):
        self.sql(
            """INSERT OR IGNORE INTO queue(uid,body,kind,priority,due,tag)
                    VALUES(?,?,?,?,?,?)""",
            (uid, body, kind, self.access(uid)["priority"], now(), tag),
        )

    def reminders(self):
        for row in self.sql(
            """SELECT * FROM grants WHERE void=0 AND start<=? AND stop BETWEEN ? AND ?
           AND NOT EXISTS(SELECT 1 FROM grants g WHERE g.uid=grants.uid AND g.void=0
               AND g.start<=grants.stop AND g.stop>grants.stop)""",
            (now(), now() - DAY, now() + 3 * DAY),
        ):
            expired = row["stop"] <= now()
            verb = "ended" if expired else "ends"
            self.enqueue(
                row["uid"],
                f"{row['tier']} {verb} {date(row['stop'])}. View access in /plans.",
                "renew",
                f"{verb}:{row['id']}",
            )

    def usage(self, ui):
        targets, cases = ui.store.conn.execute(
            "SELECT (SELECT count(*) FROM monitors),(SELECT count(*) FROM cases)"
        ).fetchone()
        # Include retained files after record deletion; tolerate files removed concurrently.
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
        if kind == "targets":
            username = value.strip().lstrip("@").lower()
            if ui.store.conn.execute(
                "SELECT 1 FROM monitors WHERE username=?", (username,)
            ).fetchone():
                return
            used = ui.store.conn.execute("SELECT count(*) FROM monitors").fetchone()[0]
        elif kind == "cases":
            used = ui.store.conn.execute("SELECT count(*) FROM cases").fetchone()[0]
        elif kind == "mib":
            used = self.usage(ui)[2] + value
            if ui.store.conn.execute("SELECT count(*) FROM evidence").fetchone()[0] >= 5000:
                raise Denied("Attachment count limit reached. Contact /help.")
        else:
            raise ValueError("Unknown quota")
        exceeded = used > plan["mib"] * 1048576 if kind == "mib" else used >= plan[kind]
        if exceeded:
            raise Denied(
                f"{plan['tier']} limit reached for {kind}. Existing records remain available. See /plans."
            )
