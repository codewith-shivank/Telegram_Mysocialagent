"""Verified fixed-term purchases on MongoDB. No redirects or third-party checkout in the bot.

Idempotency is enforced by unique indexes (order ref/external/paid charge,
grant source, referral order) and single-document atomic claims — no
multi-document transactions are assumed.
"""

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


def _pub(doc):
    if doc is None:
        return None
    out = dict(doc)
    out.pop("_id", None)
    return out


class Billing:
    def __init__(self, l):
        self.l = l
        self.db = l.db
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
            enabled("PUBLIC_LAUNCH_APPROVED") or "sandbox" not in self.l.db_name
        ):
            raise ValueError("Test mode requires an isolated sandbox database and private access")
        self.orders_c = self.db["orders"]
        self.checks_c = self.db["razorpay_checks"]
        self.web_login_c = self.db["web_login"]
        self.crypto_c = self.db["crypto_invoices"]
        self.environment_c = self.db["environment"]
        self.orders_c.create_index("ref", unique=True)
        self.orders_c.create_index("external", unique=True, sparse=True)
        self.orders_c.create_index("paid", unique=True, sparse=True)
        self.orders_c.create_index([("uid", 1), ("_id", -1)])
        self.checks_c.create_index("pid", unique=True, sparse=True)
        self.checks_c.create_index("refund_id", unique=True, sparse=True)
        self.checks_c.create_index("next_check")
        self.crypto_c.create_index("tx_hash", unique=True, sparse=True)
        environment = self.environment_c.find_one({"_id": "singleton"})
        if environment and environment.get("mode") == "test" and self.mode != "test":
            raise ValueError("Sandbox data cannot be reused outside the test environment")
        if self.mode != "off":
            if environment and environment.get("mode") not in (None, self.mode):
                raise ValueError("Cannot reuse a test payment database in live mode")
            self.environment_c.update_one(
                {"_id": "singleton"},
                {"$setOnInsert": {"_id": "singleton", "mode": self.mode}},
                upsert=True,
            )
            self.stars = enabled("STARS_ENABLED")
            self.razor = enabled("RAZORPAY_ENABLED")
            self.crypto = enabled("CRYPTO_ENABLED")
            if self.razor and not (
                self.secret and self.hook and self.key.startswith("rzp_" + self.mode + "_")
            ):
                raise ValueError("Incomplete or mismatched Razorpay credentials")

    def token(self, uid, kind):
        key = secrets.token_urlsafe(24)
        self.web_login_c.delete_many(
            {"$or": [{"expires": {"$lte": now()}}, {"uid": int(uid), "kind": kind}]}
        )
        self.web_login_c.insert_one(
            {
                "_id": hashlib.sha256(key.encode()).hexdigest(),
                "uid": int(uid),
                "expires": now() + (120 if kind == "code" else 1800),
                "kind": kind,
            }
        )
        return key

    def authenticate(self, key, kind):
        digest = hashlib.sha256(key.encode()).hexdigest()
        query = {"_id": digest, "kind": kind, "expires": {"$gt": now()}}
        if kind == "code":
            row = self.web_login_c.find_one_and_delete(query)
        else:
            row = self.web_login_c.find_one(query)
        if not row or self.l.member(row["uid"])["blocked"]:
            raise Denied("Sign in again.")
        return row["uid"]

    def order(self, ref):
        row = self.orders_c.find_one({"ref": ref, "mode": self.mode})
        if not row:
            raise Denied("Unknown order.")
        return _pub(row)

    def create(self, uid, tier, days, currency):
        if tier not in TIERS[1:] or days not in (30, 365) or self.l.member(uid)["blocked"]:
            raise Denied("Unavailable term.")
        if not ((currency == "INR" and self.razor) or (currency == "XTR" and self.stars)):
            raise Denied("Payments disabled.")
        amount = self.l.plan(tier)[currency.lower() + str(days)] * (100 if currency == "INR" else 1)
        ref = secrets.token_hex(12)
        if self.orders_c.find_one(
            {
                "uid": int(uid),
                "$or": [
                    {"status": {"$in": ("pending", "approving")}, "created": {"$gt": now() - 900}},
                    {"status": "paid", "created": {"$gt": now() - 60}},
                ],
            },
            {"_id": 1},
        ):
            raise Denied("An order already exists. Check receipts or retry in 15 minutes.")
        self.orders_c.insert_one(
            {
                "ref": ref,
                "uid": int(uid),
                "tier": tier,
                "days": days,
                "amount": amount,
                "currency": currency,
                "created": now(),
                "status": "pending",
                "mode": self.mode,
            }
        )
        return self.order(ref)

    def settle(self, ref, pid):
        if not pid:
            raise Denied("Missing charge.")
        row = self.order(ref)
        if row.get("paid") == pid:
            return row["status"]
        if row.get("paid") or self.orders_c.find_one({"paid": pid}, {"_id": 1}):
            raise Denied("Conflicting charge.")
        blocked = self.l.member(row["uid"])["blocked"]
        new_status = "review" if blocked else "paid"
        claimed = self.orders_c.find_one_and_update(
            {"ref": ref, "paid": {"$exists": False}},
            {"$set": {"paid": pid, "status": new_status}},
        )
        if not claimed:
            current = self.order(ref)
            if current.get("paid") == pid:
                return current["status"]
            raise Denied("Conflicting charge.")
        if blocked:
            self.l.event("restricted_payment_review", row["uid"])
            return "review"
        start, stop = self.l.grant(row["uid"], row["tier"], row["days"], "order:" + ref)
        self.l.credit_referral(row["uid"], ref, row["amount"], row["currency"])
        self.l.enqueue(
            row["uid"],
            f"Receipt {ref}\n{row['tier']} · {price(row['amount'], row['currency'])}\n{date(start)} → {date(stop)}\nNo auto-renewal. /paysupport",
            tag="receipt:" + ref,
        )
        return "paid"

    def reverse(self, ref, pid):
        row = self.order(ref)
        if not pid or row.get("paid") not in (None, pid):
            raise Denied("Mismatched refund.")
        if row["status"] == "refunded":
            return
        claimed = self.orders_c.find_one_and_update(
            {"ref": ref, "status": {"$ne": "refunded"}},
            {"$set": {"status": "refunded", "paid": pid}},
        )
        if not claimed:
            return
        self.checks_c.update_one({"_id": ref}, {"$set": {"next_check": None}})
        self.l.grants_c.update_many(
            {"source": "order:" + ref}, {"$set": {"void": 1}}
        )
        self.l.reverse_referral(ref)
        self.l.queue_c.update_one(
            {"tag": "receipt:" + ref, "done": 0}, {"$set": {"done": 2}}
        )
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
            self.orders_c.update_one({"ref": ref}, {"$set": {"external": order["id"]}})
        except Exception:
            self.orders_c.update_one({"ref": ref}, {"$set": {"status": "failed"}})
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
            or not row.get("external")
            or data["razorpay_order_id"] != row["external"]
        ):
            raise Denied("Order mismatch.")
        verify(self.secret, f"{row['external']}|{pid}".encode(), data["razorpay_signature"])
        return await self.reconcile(row, pid)

    async def payment(self, row, pid):
        if (not self.razor or not re.fullmatch(r"pay_[A-Za-z0-9]+", pid)
                or not row.get("external") or row["mode"] != self.mode):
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
            current = self.order(ref)
            if current.get("paid") or current["status"] not in ("pending", "failed"):
                return current["status"]
            if self.l.member(row["uid"])["blocked"]:
                raise Denied("Restricted account.")
            self.checks_c.update_one(
                {"_id": ref},
                {
                    "$setOnInsert": {
                        "_id": ref,
                        "ref": ref,
                        "pid": pid,
                        "capture_sent": 0,
                        "attempts": 0,
                        "next_check": now() + 60,
                    }
                },
                upsert=True,
            )
            check = self.checks_c.find_one({"_id": ref})
            if not check or check.get("pid") != pid:
                raise Denied("Conflicting authorization.")
            if not (allow_capture and self.manual_capture and not check.get("capture_sent")):
                return "pending"
            # Claim before network I/O. A racing webhook must never issue a second capture.
            claimed = self.checks_c.find_one_and_update(
                {"_id": ref, "capture_sent": 0}, {"$set": {"capture_sent": 1}}
            )
            if not claimed:
                return "pending"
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
            current = self.order(ref)
            if not current.get("paid"):
                check = self.checks_c.find_one({"_id": ref})
                if check and check.get("pid") == pid and not check.get("refund_id"):
                    self.checks_c.delete_one({"_id": ref})
                self.orders_c.update_one(
                    {"ref": ref, "paid": {"$exists": False}}, {"$set": {"status": "failed"}}
                )
            return "failed"
        if (
            payment["status"] != "captured"
            or payment["captured"] is not True
            or payment["amount_refunded"] != 0
        ):
            return "pending"
        status = self.settle(ref, pid)
        if status in ("paid","review"):
            self.checks_c.update_one(
                {"_id": ref, "refund_id": {"$exists": False}}, {"$set": {"next_check": None}}
            )
        return status

    async def webhook(self, raw, signature):
        if not self.razor:
            raise Denied("Unavailable.")
        verify(self.hook, raw, signature)
        data = json.loads(raw)
        if data["event"] in ("payment.authorized", "payment.captured", "payment.failed", "order.paid"):
            entity = data["payload"]["payment"]["entity"]
            row = self.orders_c.find_one({"external": entity["order_id"], "mode": self.mode})
            if row:
                await self.reconcile(_pub(row), entity["id"], allow_capture=data["event"]=="payment.authorized")
        elif data["event"] in ("refund.processed", "refund.failed"):
            refund = data["payload"]["refund"]["entity"]
            pid = refund["payment_id"]
            row = self.orders_c.find_one({"paid": pid, "currency": "INR", "mode": self.mode})
            if (
                row
                and data["event"] == "refund.processed"
                and refund["status"] == "processed"
                and refund["amount"] == row["amount"]
            ):
                self.reverse(row["ref"], pid)
            elif row and data["event"] == "refund.failed":
                check = self.checks_c.find_one({"_id": row["ref"]})
                if check and check.get("refund_id") and check["refund_id"] == refund.get("id"):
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
        check = self.checks_c.find_one({"_id": ref})
        if not (self.razor and row["currency"]=="INR" and check and check.get("pid")==row["paid"]
                and re.fullmatch(r"rfnd_[A-Za-z0-9]+", check.get("refund_id") or "")):
            raise Denied("No matching refund to check.")
        result = await self.api("refunds/"+check["refund_id"])
        self._validate_refund(row, result)
        if result["id"] != check["refund_id"]:
            raise Denied("Refund ID mismatch.")
        if result["status"]=="processed":
            self.reverse(ref,row["paid"])
        elif result["status"]=="failed":
            claimed = self.orders_c.find_one_and_update(
                {"ref": ref, "status": "refunding"}, {"$set": {"status": "refund_failed"}}
            )
            if claimed:
                self.l.event("refund_failed", row["uid"])
            self.checks_c.update_one({"_id": ref}, {"$set": {"next_check": None}})
        return self.order(ref)["status"]

    async def follow_up(self):
        """Read-only provider requests for unsettled captures and pending refunds."""
        if not self.razor:
            return
        checks = list(
            self.checks_c.find(
                {"next_check": {"$lte": now(), "$ne": None}}
            ).sort("next_check", 1).limit(10)
        )
        for check in checks:
            ref = check["ref"]
            order_doc = self.orders_c.find_one({"ref": ref, "mode": self.mode}, {"_id": 1})
            if not order_doc:
                continue
            tries = check.get("attempts", 0) + 1
            due = now()+min(3600,60*2**min(tries,6)) if tries<72 else None
            claimed = self.checks_c.find_one_and_update(
                {"_id": ref, "next_check": check.get("next_check")},
                {"$set": {"attempts": tries, "next_check": due}},
            )
            if not claimed:
                continue
            try:
                if check.get("refund_id"):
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
                claimed = self.orders_c.find_one_and_update(
                    {"ref": row["ref"], "status": "pending"},
                    {"$set": {"status": "approving"}},
                )
                ok = (
                    not self.l.member(uid)["blocked"]
                    and row["created"] > now() - 900
                    and claimed is not None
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

    def orders_for(self, uid, limit=12):
        rows = self.orders_c.find({"uid": int(uid)}).sort("_id", -1).limit(limit)
        return [_pub(d) for d in rows]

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
            self.orders_c.update_many(
                {
                    "uid": int(uid),
                    "status": "pending",
                    "currency": "XTR",
                    "created": {"$lte": now() - 900},
                },
                {"$set": {"status": "expired"}},
            )
            rows = self.orders_for(uid)
            lines = [
                f"{r['ref']} · {r['status']}\n{date(r['created'])} · {r['tier']} {r['days']}d · {price(r['amount'], r['currency'])}"
                for r in rows
            ]
            keys = [
                ("Cancel unpaid Stars invoice", "cancelinvoice:" + doc["ref"])
                for doc in self.orders_c.find(
                    {"status": "pending", "uid": int(uid), "currency": "XTR"}, {"ref": 1}
                )
            ]
            await show(
                "Recent orders\n\n" + ("\n\n".join(lines) or "No orders."),
                keys + [("Payment support", "ticket")] + back,
            )
        elif action.startswith("cancelinvoice:"):
            claimed = self.orders_c.find_one_and_update(
                {
                    "ref": action.split(":")[1],
                    "uid": int(uid),
                    "status": "pending",
                    "currency": "XTR",
                },
                {"$set": {"status": "cancelled"}},
            )
            if not claimed:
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
        totals = {}
        for doc in self.orders_c.find({"status": "paid"}, {"amount": 1, "currency": 1}):
            totals[doc["currency"]] = totals.get(doc["currency"], 0) + doc["amount"]
        rows = [
            _pub(d)
            for d in self.orders_c.find(
                {}, {"ref": 1, "uid": 1, "tier": 1, "status": 1, "amount": 1, "currency": 1}
            ).sort("_id", -1)
        ]
        return "Payments · " + self.mode + " · " + (
            " / ".join(price(n, c) for c, n in totals.items()) or "No sales"
        ), rows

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
        if not (self.stars if stars else self.razor):
            raise Denied("Refund unavailable.")
        claimed = self.orders_c.find_one_and_update(
            {"ref": ref, "status": {"$in": ("paid", "review")}},
            {"$set": {"status": "refunding"}},
        )
        if not claimed:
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
                self.checks_c.update_one(
                    {"_id": ref},
                    {
                        "$set": {
                            "ref": ref,
                            "pid": pid,
                            "refund_id": result["id"],
                            "next_check": now() + 60,
                            "attempts": 0,
                        },
                        "$setOnInsert": {"_id": ref, "capture_sent": 0},
                    },
                    upsert=True,
                )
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
        self.orders_c.insert_one(
            {
                "ref": ref,
                "uid": int(uid),
                "tier": tier,
                "days": days,
                "amount": amount,
                "currency": "USDC",
                "created": now(),
                "status": "pending",
                "mode": self.mode,
            }
        )
        self.crypto_c.insert_one(
            {"_id": ref, "ref": ref, "expires_at": expires_at, "network": "SIM_USDC"}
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
        expired_refs = [
            d["ref"] for d in self.crypto_c.find({"expires_at": {"$lte": now()}}, {"ref": 1})
        ]
        if expired_refs:
            self.orders_c.update_many(
                {
                    "ref": {"$in": expired_refs},
                    "status": "pending",
                    "currency": "USDC",
                },
                {"$set": {"status": "expired"}},
            )

    def crypto_webhook(self, raw, signature):
        if not self.crypto or self.mode != "test":
            raise Denied("Crypto payments are disabled.")
        verify(self.crypto_hook, raw, signature)
        data = json.loads(raw)
        ref = data["ref"]
        row = self.order(ref)
        inv_doc = self.crypto_c.find_one({"_id": ref})
        inv = _pub(inv_doc) if inv_doc else None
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
            self.crypto_c.update_one({"_id": ref}, {"$set": {"tx_hash": tx_hash}})
            return self.settle(ref, tx_hash)
        if event == "invoice.refunded":
            if int(data["amount"]) != row["amount"] or data["currency"] != "USDC":
                raise Denied("Crypto refund mismatch.")
            self.reverse(ref, tx_hash)
            return "refunded"
        raise Denied("Unsupported crypto event.")
