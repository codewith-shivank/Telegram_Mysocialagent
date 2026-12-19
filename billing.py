"""Verified fixed-term purchases. No redirects or third-party checkout in the bot."""

import hashlib
import hmac
import json
import os
import re
import secrets
import uuid

import httpx
from telegram import LabeledPrice

from membership import TIERS, Denied, date, enabled, now


def verify(secret, payload, supplied):
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    if (
        not secret
        or not re.fullmatch("[a-f0-9]{64}", supplied)
        or not hmac.compare_digest(expected, supplied)
    ):
        raise Denied("Invalid signature.")


CRYPTO_PRICES = {("Pro", 30): 2500, ("Pro", 365): 25000, ("Premium", 30): 3000, ("Premium", 365): 30000}


def price(amount, currency):
    if currency == "INR":
        return f"₹{amount / 100:,.2f}"
    if currency == "USDC":
        return f"${amount / 100:,.2f} USDC"
    return f"{amount} Stars"


class Billing:
    def __init__(self, l):
        self.l = l
        self.sql = l.sql
        self.mode = os.getenv("PAYMENTS_MODE", "off")
        self.key = os.getenv("RAZORPAY_KEY_ID", "")
        self.secret = os.getenv("RAZORPAY_KEY_SECRET", "")
        self.hook = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
        self.stars = False
        self.razor = False
        self.crypto = False
        self.crypto_hook = os.getenv("CRYPTO_WEBHOOK_SECRET", "")
        self.manual_capture = enabled("RAZORPAY_MANUAL_CAPTURE")
        if self.mode not in ("test", "live", "off"):
            raise ValueError("Invalid payments mode")
        if self.mode == "live" and not all(
            enabled(k)
            for k in ("PRICING_APPROVED", "PAYMENT_TESTS_APPROVED", "LIVE_PAYMENTS_APPROVED")
        ):
            raise ValueError("Live approvals missing")
        if self.mode == "test" and (
            enabled("PUBLIC_LAUNCH_APPROVED") or self.l.folder.name != "sandbox"
        ):
            raise ValueError("Test mode requires an isolated sandbox directory and private access")
        self.l.db.executescript("""
        CREATE TABLE IF NOT EXISTS orders(
            ref TEXT PRIMARY KEY, uid INTEGER REFERENCES members, tier TEXT, days INTEGER,
            amount INTEGER, currency TEXT, created INTEGER, external TEXT UNIQUE,
            paid TEXT UNIQUE, status TEXT, mode TEXT);
        CREATE INDEX IF NOT EXISTS receipts ON orders(uid,created);
        CREATE TABLE IF NOT EXISTS razorpay_checks(
            ref TEXT PRIMARY KEY REFERENCES orders, pid TEXT UNIQUE NOT NULL,
            capture_sent INTEGER NOT NULL DEFAULT 0, refund_id TEXT UNIQUE,
            next_check INTEGER, attempts INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS checks_due ON razorpay_checks(next_check);
        CREATE TABLE IF NOT EXISTS web_login(digest TEXT PRIMARY KEY,uid INTEGER,expires INTEGER,kind TEXT);
        CREATE TABLE IF NOT EXISTS crypto_invoices(
            ref TEXT PRIMARY KEY REFERENCES orders,
            expires_at INTEGER NOT NULL,
            tx_hash TEXT UNIQUE,
            network TEXT NOT NULL DEFAULT 'SIM_USDC');
        """)
        l.sql("CREATE TABLE IF NOT EXISTS environment(mode TEXT PRIMARY KEY)")
        sandbox = l.sql("SELECT 1 FROM environment WHERE mode='test'").fetchone()
        if sandbox and self.mode != "test":
            raise ValueError("Sandbox data cannot be reused outside the test environment")
        if self.mode != "off":
            with l.atomic():
                if l.sql("SELECT 1 FROM environment WHERE mode<>?", (self.mode,)).fetchone():
                    raise ValueError("Cannot reuse a test payment database in live mode")
                l.sql("INSERT OR IGNORE INTO environment VALUES(?)", (self.mode,))
            self.stars = enabled("STARS_ENABLED")
            self.razor = enabled("RAZORPAY_ENABLED")
            self.crypto = enabled("CRYPTO_ENABLED")
            if self.razor and not (
                self.secret and self.hook and self.key.startswith("rzp_" + self.mode + "_")
            ):
                raise ValueError("Incomplete or mismatched Razorpay credentials")

    def token(self, uid, kind):
        key = secrets.token_urlsafe(24)
        self.sql("DELETE FROM web_login WHERE expires<=? OR (uid=? AND kind=?)", (now(), uid, kind))
        self.sql(
            "INSERT INTO web_login VALUES(?,?,?,?)",
            (
                hashlib.sha256(key.encode()).hexdigest(),
                uid,
                now() + (120 if kind == "code" else 1800),
                kind,
            ),
        )
        return key

    def authenticate(self, key, kind):
        digest = hashlib.sha256(key.encode()).hexdigest()
        query = "DELETE FROM web_login" if kind == "code" else "SELECT uid FROM web_login"
        row = self.sql(
            query
            + " WHERE digest=? AND kind=? AND expires>?"
            + (" RETURNING uid" if kind == "code" else ""),
            (digest, kind, now()),
        ).fetchone()
        if not row or self.l.member(row[0])["blocked"]:
            raise Denied("Sign in again.")
        return row[0]

    def order(self, ref):
        row = self.sql("SELECT * FROM orders WHERE ref=? AND mode=?", (ref, self.mode)).fetchone()
        if not row:
            raise Denied("Unknown order.")
        return row

    def create(self, uid, tier, days, currency):
        if tier not in TIERS[1:] or days not in (30, 365) or self.l.member(uid)["blocked"]:
            raise Denied("Unavailable term.")
        if not ((currency == "INR" and self.razor) or (currency == "XTR" and self.stars)):
            raise Denied("Payments disabled.")
        amount = self.l.plan(tier)[currency.lower() + str(days)] * (100 if currency == "INR" else 1)
        ref = secrets.token_hex(12)
        with self.l.atomic():
            if self.sql(
                """SELECT 1 FROM orders WHERE uid=? AND
                ((status IN ('pending','approving') AND created>?) OR
                 (status='paid' AND created>?))""",
                (uid, now() - 900, now() - 60),
            ).fetchone():
                raise Denied("An order already exists. Check receipts or retry in 15 minutes.")
            self.sql(
                "INSERT INTO orders VALUES(?,?,?,?,?,?,?,NULL,NULL,'pending',?)",
                (ref, uid, tier, days, amount, currency, now(), self.mode),
            )
        return self.order(ref)

    def settle(self, ref, pid):
        if not pid:
            raise Denied("Missing charge.")
        with self.l.atomic():
            row = self.order(ref)
            if row["paid"] == pid:
                return row["status"]
            if row["paid"] or self.sql("SELECT 1 FROM orders WHERE paid=?", (pid,)).fetchone():
                raise Denied("Conflicting charge.")
            if self.l.member(row["uid"])["blocked"]:
                self.sql("UPDATE orders SET paid=?,status='review' WHERE ref=?", (pid, ref))
                self.l.event("restricted_payment_review", row["uid"])
                return "review"
            self.sql("UPDATE orders SET paid=?,status='paid' WHERE ref=?", (pid, ref))
            start, stop = self.l.grant(row["uid"], row["tier"], row["days"], "order:" + ref)
            self.l.credit_referral(row["uid"], ref, row["amount"], row["currency"])
            self.l.enqueue(
                row["uid"],
                f"Receipt {ref}\n{row['tier']} · {price(row['amount'], row['currency'])}\n{date(start)} → {date(stop)}\nNo auto-renewal. /paysupport",
                tag="receipt:" + ref,
            )
            return "paid"

    def reverse(self, ref, pid):
        with self.l.atomic():
            row = self.order(ref)
            if not pid or row["paid"] not in (None, pid):
                raise Denied("Mismatched refund.")
            if row["status"] == "refunded":
                return
            self.sql("UPDATE orders SET status='refunded',paid=? WHERE ref=?", (pid, ref))
            self.sql("UPDATE razorpay_checks SET next_check=NULL WHERE ref=?", (ref,))
            self.sql("UPDATE grants SET void=1 WHERE source=?", ("order:" + ref,))
            self.l.reverse_referral(ref)
            self.sql("UPDATE queue SET done=2 WHERE tag=? AND done=0", ("receipt:" + ref,))
            self.l.enqueue(row["uid"], f"Refund processed · {ref}", tag="refund:" + ref)

    async def api(self, path, body=None, headers=None):
        async with httpx.AsyncClient(
            auth=(self.key, self.secret), timeout=12, trust_env=False
        ) as client:
            response = await client.request(
                "GET" if body is None else "POST",
                "https://api.razorpay.com/v1/" + path,
                json=body,
                headers=headers,
            )
            response.raise_for_status()
            return response.json()

    async def checkout(self, uid, tier, days):
        row = self.create(uid, tier, days, "INR")
        ref = row["ref"]
        try:
            order = await self.api(
                "orders", {"amount": row["amount"], "currency": "INR", "receipt": ref}
            )
            if (
                not re.fullmatch(r"order_[A-Za-z0-9]+", order["id"])
                or order["amount"] != row["amount"]
                or order["currency"] != "INR"
                or order["receipt"] != ref
            ):
                raise Denied("Invalid order response.")
            self.sql("UPDATE orders SET external=? WHERE ref=?", (order["id"], ref))
        except Exception:
            self.sql("UPDATE orders SET status='failed' WHERE ref=?", (ref,))
            raise
        return dict(
            key=self.key,
            order_id=order["id"],
            amount=row["amount"],
            currency="INR",
            name="MySocialAgent",
            description=f"{tier} · {days} days",
            ref=ref,
        )

    async def confirmation(self, uid, data):
        row = self.order(data["ref"])
        pid = data["razorpay_payment_id"]
        if (
            not self.razor
            or row["uid"] != uid
            or not row["external"]
            or data["razorpay_order_id"] != row["external"]
        ):
            raise Denied("Order mismatch.")
        verify(self.secret, f"{row['external']}|{pid}".encode(), data["razorpay_signature"])
        return await self.reconcile(row, pid)

    async def payment(self, row, pid):
        if (not self.razor or not re.fullmatch(r"pay_[A-Za-z0-9]+", pid)
                or not row["external"] or row["mode"] != self.mode):
            raise Denied("Unavailable payment.")
        payment = await self.api("payments/" + pid)
        if (
            payment["id"] != pid
            or payment["order_id"] != row["external"]
            or payment["currency"] != "INR"
            or payment["amount"] != row["amount"]
            or row["currency"] != "INR"
        ):
            raise Denied("Payment mismatch.")
        return payment

    async def reconcile(self, row, pid, *, allow_capture=True):
        payment = await self.payment(row, pid)
        ref = row["ref"]
        if payment["status"] == "authorized" and payment["captured"] is False and payment["amount_refunded"] == 0:
            with self.l.atomic():
                current = self.order(ref)
                if current["paid"] or current["status"] not in ("pending", "failed"):
                    return current["status"]
                if self.l.member(row["uid"])["blocked"]:
                    raise Denied("Restricted account.")
                self.sql("""INSERT OR IGNORE INTO razorpay_checks(ref,pid,next_check)
                    VALUES(?,?,?)""", (ref,pid,now()+60))
                check = self.sql("SELECT * FROM razorpay_checks WHERE ref=?", (ref,)).fetchone()
                if not check or check["pid"] != pid:
                    raise Denied("Conflicting authorization.")
                if not (allow_capture and self.manual_capture and not check["capture_sent"]):
                    return "pending"
                # Claim before network I/O. A racing webhook must never issue a second capture.
                self.sql("UPDATE razorpay_checks SET capture_sent=1 WHERE ref=?", (ref,))
            try:
                await self.api(f"payments/{pid}/capture", {"amount":row["amount"],"currency":"INR"})
            except httpx.HTTPError:
                # Automatic capture may already have won, or a request may have timed out.
                self.l.event("capture_recheck",row["uid"])
            payment = await self.payment(row, pid)
        if payment["status"] == "refunded" and payment["amount_refunded"] == row["amount"]:
            self.reverse(ref, pid)
            return "refunded"
        if payment["status"] == "failed":
            self.sql("DELETE FROM razorpay_checks WHERE ref=? AND pid=? AND refund_id IS NULL AND NOT EXISTS (SELECT 1 FROM orders WHERE ref=? AND paid IS NOT NULL)",(ref,pid,ref))
            self.sql("UPDATE orders SET status='failed' WHERE ref=? AND paid IS NULL", (ref,))
            return "failed"
        if (
            payment["status"] != "captured"
            or payment["captured"] is not True
            or payment["amount_refunded"] != 0
        ):
            return "pending"
        status = self.settle(ref, pid)
        if status in ("paid","review"):
            self.sql("UPDATE razorpay_checks SET next_check=NULL WHERE ref=? AND refund_id IS NULL", (ref,))
        return status

    async def webhook(self, raw, signature):
        if not self.razor:
            raise Denied("Unavailable.")
        verify(self.hook, raw, signature)
        data = json.loads(raw)
        if data["event"] in ("payment.authorized", "payment.captured", "payment.failed", "order.paid"):
            entity = data["payload"]["payment"]["entity"]
            row = self.sql(
                "SELECT * FROM orders WHERE external=? AND mode=?", (entity["order_id"], self.mode)
            ).fetchone()
            if row:
                await self.reconcile(row, entity["id"], allow_capture=data["event"]=="payment.authorized")
        elif data["event"] in ("refund.processed", "refund.failed"):
            refund = data["payload"]["refund"]["entity"]
            pid = refund["payment_id"]
            row = self.sql(
                "SELECT * FROM orders WHERE paid=? AND currency='INR' AND mode=?", (pid, self.mode)
            ).fetchone()
            if (
                row
                and data["event"] == "refund.processed"
                and refund["status"] == "processed"
                and refund["amount"] == row["amount"]
            ):
                self.reverse(row["ref"], pid)
            elif row and data["event"] == "refund.failed":
                check = self.sql("SELECT refund_id FROM razorpay_checks WHERE ref=?", (row["ref"],)).fetchone()
                if check and check["refund_id"] and check["refund_id"] == refund.get("id"):
                    await self.refresh_refund(row["ref"])
                else:
                    self.l.event("refund_review", row["uid"])

    def _validate_refund(self, row, result):
        if (not re.fullmatch(r"rfnd_[A-Za-z0-9]+", result.get("id",""))
            or result["payment_id"] != row["paid"]
            or result["amount"] != row["amount"] or result["currency"] != "INR"
            or result["status"] not in ("pending","failed","processed")):
            raise Denied("Refund does not match this payment.")

    async def refresh_refund(self, ref):
        """Confirm a full refund against its provider ID. Never initiates a refund."""
        row = self.order(ref)
        check = self.sql("SELECT * FROM razorpay_checks WHERE ref=?", (ref,)).fetchone()
        if not (self.razor and row["currency"]=="INR" and check and check["pid"]==row["paid"]
                and re.fullmatch(r"rfnd_[A-Za-z0-9]+", check["refund_id"] or "")):
            raise Denied("No matching refund to check.")
        result = await self.api("refunds/"+check["refund_id"])
        self._validate_refund(row, result)
        if result["id"] != check["refund_id"]:
            raise Denied("Refund ID mismatch.")
        if result["status"]=="processed":
            self.reverse(ref,row["paid"])
        elif result["status"]=="failed":
            with self.l.atomic():
                if self.sql("UPDATE orders SET status='refund_failed' WHERE ref=? AND status='refunding'",(ref,)).rowcount:
                    self.l.event("refund_failed", row["uid"])
                self.sql("UPDATE razorpay_checks SET next_check=NULL WHERE ref=?", (ref,))
        return self.order(ref)["status"]

    async def follow_up(self):
        """Read-only provider requests for unsettled captures and pending refunds."""
        if not self.razor:
            return
        rows = self.sql("""SELECT c.* FROM razorpay_checks c JOIN orders o ON o.ref=c.ref
            WHERE c.next_check<=? AND o.mode=? ORDER BY c.next_check LIMIT 10""", (now(),self.mode)).fetchall()
        for check in rows:
            ref = check["ref"]
            tries = check["attempts"] + 1
            due = now()+min(3600,60*2**min(tries,6)) if tries<72 else None
            if not self.sql("UPDATE razorpay_checks SET attempts=?,next_check=? WHERE ref=? AND next_check=?",
                            (tries,due,ref,check["next_check"])).rowcount:
                continue
            try:
                if check["refund_id"]:
                    await self.refresh_refund(ref)
                else:
                    await self.reconcile(self.order(ref),check["pid"],allow_capture=False)
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                self.l.event("payment_recheck_error")
            if due is None and self.order(ref)["status"] in ("pending","refunding"):
                self.l.event("payment_review_required",self.order(ref)["uid"])

    def validate_star(self, uid, p):
        row = self.order(p.invoice_payload)
        if not (
            self.stars
            and row["uid"] == uid
            and row["currency"] == p.currency == "XTR"
            and row["amount"] == p.total_amount
        ):
            raise Denied("Invalid invoice.")
        return row

    async def telegram(self, update):
        query = getattr(update, "pre_checkout_query", None)
        if query:
            try:
                uid = query.from_user.id
                row = self.validate_star(uid, query)
                ok = (
                    not self.l.member(uid)["blocked"]
                    and row["created"] > now() - 900
                    and self.sql(
                        "UPDATE orders SET status='approving' WHERE ref=? AND status='pending'",
                        (row["ref"],),
                    ).rowcount
                    == 1
                )
            except Denied:
                ok = False
            await query.answer(
                ok=ok, error_message=None if ok else "Order unavailable or expired. Reopen /plans."
            )
            return True
        msg = update.effective_message
        paid = getattr(msg, "successful_payment", None)
        refund = getattr(msg, "refunded_payment", None)
        if not (paid or refund):
            return False
        uid = update.effective_chat.id
        row = self.validate_star(uid, paid or refund)
        if paid:
            self.settle(row["ref"], paid.telegram_payment_charge_id)
        else:
            self.reverse(row["ref"], refund.telegram_payment_charge_id)
        return True

    async def panel(self, uid, action, ctx, show):
        back = [("‹ Plans", "plans")]
        if action == "webcode":
            if not self.razor:
                raise Denied("Web sign-in is disabled.")
            key = self.token(uid, "code")
            await show(
                "Your one-time MySocialAgent web sign-in code expires in two minutes. Never share it with another person.\n\n"
                + key,
                [("Copy sign-in code", "copy:" + key)] + back,
            )
        elif action == "receipts":
            self.sql(
                "UPDATE orders SET status='expired' WHERE uid=? AND status='pending' AND currency='XTR' AND created<=?",
                (uid, now() - 900),
            )
            rows = self.sql("SELECT * FROM orders WHERE uid=? ORDER BY rowid DESC LIMIT 12", (uid,))
            lines = [
                f"{r['ref']} · {r['status']}\n{date(r['created'])} · {r['tier']} {r['days']}d · {price(r['amount'], r['currency'])}"
                for r in rows
            ]
            keys = [
                ("Cancel unpaid Stars invoice", "cancelinvoice:" + row[0])
                for row in self.sql(
                    "SELECT ref FROM orders WHERE status='pending' AND uid=? AND currency='XTR'",
                    (uid,),
                )
            ]
            await show(
                "Recent orders\n\n" + ("\n\n".join(lines) or "No orders."),
                keys + [("Payment support", "ticket")] + back,
            )
        elif action.startswith("cancelinvoice:"):
            if not self.sql(
                "UPDATE orders SET status='cancelled' WHERE ref=? AND uid=? AND status='pending' AND currency='XTR'",
                (action.split(":")[1], uid),
            ).rowcount:
                raise Denied("Check current order status in /receipts.")
            await show("Unpaid invoice cancelled.", back)
        elif action == "offers" and self.stars:
            keys = [
                (f"{t} · {d} days · ⭐ {self.l.plan(t)['xtr' + str(d)]}", f"buy:{t}:{d}")
                for t in TIERS[1:]
                for d in (30, 365)
            ]
            await show(
                "One-time purchase · no auto-renewal\nPremium starts immediately. Remaining Pro time continues to run. Downgrades wait until expiry. Review /terms and /refund. Choose a term to accept and request an invoice.",
                keys + back,
            )
        elif action.startswith("buy:") and self.stars:
            _, tier, days = action.split(":")
            row = self.create(uid, tier, int(days), "XTR")
            await ctx.bot.send_invoice(
                chat_id=uid,
                title=f"MySocialAgent {tier}",
                description=f"{days} days · fixed term · no auto-renewal",
                payload=row["ref"],
                currency="XTR",
                prices=[LabeledPrice(tier, row["amount"])],
                provider_token="",
                start_parameter="plans",
            )
            await show("Invoice sent. Access starts after Telegram confirms payment.", back)
        else:
            return False
        return True

    def report(self):
        totals = self.sql(
            "SELECT currency,sum(amount) FROM orders WHERE status='paid' GROUP BY currency"
        )
        return "Payments · " + self.mode + " · " + (
            " / ".join(price(n, c) for c, n in totals) or "No sales"
        ), "SELECT ref,uid,tier,status,amount,currency FROM orders ORDER BY rowid DESC"

    async def review(self, ref, show):
        row = self.order(ref)
        if row["status"] not in ("paid", "review"):
            raise Denied("No refundable payment.")
        await show(
            f"Refund {price(row['amount'], row['currency'])} to {row['uid']} and revoke term?\n{ref}",
            [("Confirm full refund", "ops:return:" + ref), ("Cancel", "admin")],
        )

    async def refund(self, ref, bot):
        row = self.order(ref)
        stars = row["currency"] == "XTR"
        if (
            not (self.stars if stars else self.razor)
            or not self.sql(
                "UPDATE orders SET status='refunding' WHERE ref=? AND status IN ('paid','review')",
                (ref,),
            ).rowcount
        ):
            raise Denied("Refund unavailable.")
        pid = row["paid"]
        try:
            if stars:
                if await bot.refund_star_payment(
                    user_id=row["uid"], telegram_payment_charge_id=pid
                ):
                    self.reverse(ref, pid)
            else:
                payment = await self.payment(row,pid)
                if payment["status"]=="refunded" and payment["amount_refunded"]==row["amount"]:
                    self.reverse(ref,pid)
                    return "refunded"
                if (payment["status"]!="captured" or payment["captured"] is not True
                    or payment["amount_refunded"]!=0 or payment.get("refund_status")):
                    raise Denied("Payment is not fully refundable.")
                result = await self.api(
                    f"payments/{pid}/refund",
                    {"amount": row["amount"], "speed":"normal"},
                    {"X-Refund-Idempotency": str(uuid.uuid5(uuid.NAMESPACE_URL, ref))},
                )
                self._validate_refund(row,result)
                self.sql("""INSERT INTO razorpay_checks(ref,pid,refund_id,next_check) VALUES(?,?,?,?)
                    ON CONFLICT(ref) DO UPDATE SET refund_id=excluded.refund_id,
                    pid=excluded.pid, next_check=excluded.next_check, attempts=0""",
                    (ref,pid,result["id"],now()+60))
                return await self.refresh_refund(ref)
            return self.order(ref)["status"]
        except Exception:
            self.l.event("refund_review", row["uid"])
            raise Denied("Review provider status before retrying.") from None

    def crypto_checkout(self, uid, tier, days):
        """Simulated disabled-by-default independent web crypto adapter."""
        if not self.crypto or self.mode != "test":
            raise Denied("Crypto payments are disabled.")
        if (tier, days) not in CRYPTO_PRICES or self.l.member(uid)["blocked"]:
            raise Denied("Unavailable crypto term.")
        amount = CRYPTO_PRICES[(tier, days)]
        ref = secrets.token_hex(12)
        expires_at = now() + 1800
        with self.l.atomic():
            self.sql(
                "INSERT INTO orders VALUES(?,?,?,?,?,?,?,NULL,NULL,'pending',?)",
                (ref, uid, tier, days, amount, "USDC", now(), self.mode),
            )
            self.sql(
                "INSERT INTO crypto_invoices(ref, expires_at, tx_hash, network) VALUES(?,?,NULL,'SIM_USDC')",
                (ref, expires_at),
            )
        return {
            "ref": ref,
            "amount": amount,
            "currency": "USDC",
            "network": "SIM_USDC",
            "address": "sim:0x" + ref[:20],
            "expires_at": expires_at,
        }

    def crypto_expire(self):
        with self.l.atomic():
            self.sql(
                """UPDATE orders SET status='expired' WHERE status='pending' AND currency='USDC'
                   AND ref IN (SELECT ref FROM crypto_invoices WHERE expires_at<=?)""",
                (now(),),
            )

    def crypto_webhook(self, raw, signature):
        if not self.crypto or self.mode != "test":
            raise Denied("Crypto payments are disabled.")
        verify(self.crypto_hook, raw, signature)
        data = json.loads(raw)
        ref = data["ref"]
        row = self.order(ref)
        inv = self.sql("SELECT * FROM crypto_invoices WHERE ref=?", (ref,)).fetchone()
        if not inv or row["currency"] != "USDC":
            raise Denied("Unknown crypto invoice.")
        event = data["event"]
        tx_hash = data["tx_hash"]
        if not re.fullmatch(r"0x[a-f0-9]{16,64}", tx_hash):
            raise Denied("Invalid transaction hash.")
        if event == "invoice.paid":
            if (
                int(data["uid"]) != row["uid"]
                or int(data["amount"]) != row["amount"]
                or data["currency"] != "USDC"
                or now() > inv["expires_at"]
            ):
                raise Denied("Crypto payment mismatch or expired.")
            self.sql("UPDATE crypto_invoices SET tx_hash=? WHERE ref=?", (tx_hash, ref))
            return self.settle(ref, tx_hash)
        if event == "invoice.refunded":
            if int(data["amount"]) != row["amount"] or data["currency"] != "USDC":
                raise Denied("Crypto refund mismatch.")
            self.reverse(ref, tx_hash)
            return "refunded"
        raise Denied("Unsupported crypto event.")
