import hashlib
import hmac
import json
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx

from billing import Billing
from membership import Denied, Ledger
from portal import create_app
from tests.mongo_fixture import drop_database, fresh_database


class PaymentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            dict(
                PAYMENTS_MODE="test",
                RAZORPAY_ENABLED="true",
                STARS_ENABLED="true",
                RAZORPAY_KEY_ID="rzp_test_fixture",
                RAZORPAY_KEY_SECRET="secret",
                RAZORPAY_WEBHOOK_SECRET="hook",
                PORTAL_ORIGIN="https://example.org",
            ),
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.mongo_client, self.db = fresh_database()
        self.addCleanup(drop_database, self.mongo_client, self.db)
        self.l = l = Ledger(self.db)
        l.register(43)
        l.register(44)
        self.b = b = Billing(l)
        self.payment = dict(
            id="pay_1",
            order_id="order_1",
            amount=19900,
            currency="INR",
            status="captured",
            captured=True,
            amount_refunded=0,
        )

        async def api(path, body=None, headers=None):
            if path == "orders":
                return dict(id="order_1", **body)
            if path == "payments/pay_1":
                return self.payment
            raise AssertionError("Unexpected provider call")

        self.api = api
        b.api = api
        self.raw = json.dumps(
            {"event": "payment.captured", "payload": {"payment": {"entity": self.payment}}}
        ).encode()
        self.sig = hmac.new(b"hook", self.raw, hashlib.sha256).hexdigest()

    async def checkout(self):
        data = await self.b.checkout(43, "Pro", 30)
        self.assertNotIn("secret", str(data))
        return dict(
            ref=data["ref"],
            razorpay_payment_id="pay_1",
            razorpay_order_id="order_1",
            razorpay_signature=hmac.new(b"secret", b"order_1|pay_1", hashlib.sha256).hexdigest(),
        )

    async def test_webhook_replay_and_out_of_order_refund(self):
        data = await self.checkout()
        with self.assertRaises(Denied):
            await self.b.webhook(self.raw + b" ", self.sig)
        await self.b.webhook(self.raw, self.sig)
        await self.b.webhook(self.raw, self.sig)
        self.assertEqual(await self.b.confirmation(43, data), "paid")
        self.assertEqual(self.l.grants_c.count_documents({}), 1)
        self.b.reverse(data["ref"], "pay_1")
        await self.b.webhook(self.raw, self.sig)
        self.assertEqual(self.l.access(43)["tier"], "Basic")

    async def test_failure_pending_and_mismatch(self):
        data = await self.checkout()
        with self.assertRaises(Denied):
            await self.b.confirmation(44, data)
        with self.assertRaises(Denied):
            await self.b.confirmation(43, {**data, "razorpay_signature": "0" * 64})
        for key, value in (("amount", 1), ("order_id", "order_2"), ("currency", "USD")):
            with patch.dict(self.payment, {key: value}), self.assertRaises(Denied):
                await self.b.confirmation(43, data)
        for status, result in [("authorized", "pending"), ("failed", "failed")]:
            self.payment.update(status=status, captured=False)
            self.assertEqual(await self.b.confirmation(43, data), result)
        self.assertEqual(self.l.access(43)["tier"], "Basic")

    async def test_star_precheckout_payment_and_refund(self):
        row = self.b.create(43, "Premium", 365, "XTR")
        p = NS(
            invoice_payload=row["ref"],
            currency="XTR",
            total_amount=3750,
            from_user=NS(id=44),
            answer=AsyncMock(),
        )
        await self.b.telegram(NS(pre_checkout_query=p))
        self.assertFalse(p.answer.await_args.kwargs["ok"])
        p.from_user.id = 43
        await self.b.telegram(NS(pre_checkout_query=p))
        self.assertTrue(p.answer.await_args.kwargs["ok"])
        self.assertEqual(self.l.access(43)["tier"], "Basic")
        p.telegram_payment_charge_id = "charge"
        update = NS(effective_chat=NS(id=43), effective_message=NS(successful_payment=p))
        await self.b.telegram(update)
        await self.b.telegram(update)
        self.assertEqual(self.l.access(43)["tier"], "Premium")
        bot = AsyncMock()
        await self.b.refund(row["ref"], bot)
        self.assertEqual(self.l.access(43)["tier"], "Basic")
        with self.assertRaises(Denied):
            await self.b.refund(row["ref"], bot)
        bot.refund_star_payment.assert_awaited_once()

    async def test_portal_cookie_origin_and_order(self):
        code = self.b.token(43, "code")
        app = create_app(self.l)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://example.org"
        ) as c:
            self.assertEqual((await c.get("/health")).status_code, 503)
            self.assertEqual((await c.get("/")).status_code, 200)
            self.assertEqual((await c.post("/login", json={"code": code})).status_code, 403)
            c.headers["Origin"] = "https://example.org"
            self.assertEqual((await c.post("/login", json={"code": code})).status_code, 200)
            self.assertEqual((await c.post("/login", json={"code": code})).status_code, 403)
            self.assertEqual((await c.post("/account", json={})).json()["tier"], "Basic")
            with patch.object(Billing, "api", side_effect=self.api):
                order = await c.post(
                    "/checkout", json={"tier": "Pro", "days": 30, "amount": 1, "agree": True}
                )
                self.assertEqual(order.json()["amount"], 19900)
                self.assertEqual(
                    (
                        await c.post(
                            "/hooks/razorpay",
                            content=self.raw,
                            headers={"x-razorpay-signature": self.sig},
                        )
                    ).status_code,
                    200,
                )
            self.assertEqual((await c.post("/account", json={})).json()["tier"], "Pro")
            await c.post("/logout", json={})
            self.assertEqual((await c.post("/account", json={})).status_code, 403)

    async def test_cancel_invoice_and_deny_reuse(self):
        row = self.b.create(43, "Pro", 30, "XTR")
        await self.b.panel(43, "cancelinvoice:" + row["ref"], None, AsyncMock())
        query = NS(
            invoice_payload=row["ref"],
            currency="XTR",
            total_amount=150,
            from_user=NS(id=43),
            answer=AsyncMock(),
        )
        await self.b.telegram(NS(pre_checkout_query=query))
        self.assertFalse(query.answer.await_args.kwargs["ok"])

    async def test_server_capture_is_once_and_rechecked(self):
        data=await self.checkout()
        self.b.manual_capture=True
        self.payment.update(status="authorized",captured=False)
        posts=[]
        async def api(path,body=None,headers=None):
            if path=="payments/pay_1/capture":
                posts.append(body)
                # A successful HTTP response alone cannot grant access.
                return {**self.payment,"status":"captured","captured":True}
            return await self.api(path,body,headers)
        self.b.api=api
        for _ in range(2):
            self.assertEqual(await self.b.confirmation(43,data),"pending")
        self.assertEqual(posts,[{"amount":19900,"currency":"INR"}])
        self.assertEqual(self.l.access(43)["tier"],"Basic")
        self.payment.update(status="captured",captured=True)
        self.b.checks_c.update_many({}, {"$set": {"next_check": 0}})
        await self.b.follow_up()
        self.assertEqual(self.l.access(43)["tier"],"Pro")
        self.assertEqual(len(posts),1)

    async def test_capture_timeout_after_success(self):
        data=await self.checkout()
        self.b.manual_capture=True
        self.payment.update(status="authorized",captured=False)
        async def api(path,body=None,headers=None):
            if path.endswith("/capture"):
                self.payment.update(status="captured",captured=True)
                raise httpx.ReadTimeout("timeout")
            return await self.api(path,body,headers)
        self.b.api=api
        self.assertEqual(await self.b.confirmation(43,data),"paid")
        self.assertEqual(self.l.access(43)["tier"],"Pro")

    async def test_authorized_mismatch_never_posts(self):
        data=await self.checkout()
        self.b.manual_capture=True
        self.payment.update(status="authorized",captured=False,amount=1)
        self.b.api=AsyncMock(side_effect=self.api)
        with self.assertRaises(Denied):
            await self.b.confirmation(43,data)
        self.b.api.assert_awaited_once_with("payments/pay_1")

    async def start_refund(self):
        data=await self.checkout()
        await self.b.confirmation(43,data)
        self.result=dict(id="rfnd_1",payment_id="pay_1",amount=19900,currency="INR",status="pending")
        self.refund_posts=[]
        async def api(path,body=None,headers=None):
            if path=="payments/pay_1/refund":
                self.refund_posts.append((body,headers))
                return self.result
            if path=="refunds/rfnd_1":
                return self.result
            return await self.api(path,body,headers)
        self.b.api=api
        ref=data["ref"]
        self.assertEqual(await self.b.refund(ref,None),"refunding")
        self.assertEqual(self.l.access(43)["tier"],"Pro")
        return ref

    async def test_pending_refund_poll_and_duplicate_protection(self):
        ref=await self.start_refund()
        with self.assertRaises(Denied):
            await self.b.refund(ref,None)
        self.assertEqual(len(self.refund_posts),1)
        body,headers=self.refund_posts[0]
        self.assertEqual(body,{"amount":19900,"speed":"normal"})
        self.assertTrue(headers["X-Refund-Idempotency"])
        self.result["status"]="processed"
        self.b.checks_c.update_many({}, {"$set": {"next_check": 0}})
        await self.b.follow_up()
        self.assertEqual(self.b.order(ref)["status"],"refunded")
        self.assertEqual(self.l.access(43)["tier"],"Basic")

    async def test_wrong_refund_or_failed_refund_keeps_access(self):
        ref=await self.start_refund()
        for key,value in [("id","rfnd_other"),("payment_id","pay_other"),("currency","USD"),("amount",10)]:
            with patch.dict(self.result,{key:value,"status":"processed"}), self.assertRaises(Denied):
                await self.b.refresh_refund(ref)
        self.result["status"]="failed"
        self.assertEqual(await self.b.refresh_refund(ref),"refund_failed")
        self.assertEqual(self.l.access(43)["tier"],"Pro")

    async def test_verified_refund_and_duplicate(self):
        data = await self.checkout()
        await self.b.confirmation(43, data)
        payload = json.dumps(
            {
                "event": "refund.processed",
                "payload": {
                    "refund": {
                        "entity": {"status": "processed", "amount": 19900, "payment_id": "pay_1"}
                    }
                },
            }
        ).encode()
        for _ in range(2):
            await self.b.webhook(payload, hmac.new(b"hook", payload, hashlib.sha256).hexdigest())
        self.assertEqual(self.l.access(43)["tier"], "Basic")
        self.assertEqual(self.b.order(data["ref"])["status"], "refunded")

    def test_approvals_and_sandbox_required(self):
        with patch.dict(os.environ, PAYMENTS_MODE="off"), self.assertRaises(ValueError):
            Billing(self.l)
        with patch.dict(os.environ, PAYMENTS_MODE="live"), self.assertRaises(ValueError):
            Billing(self.l)
        with patch.dict(os.environ, PUBLIC_LAUNCH_APPROVED="true"), self.assertRaises(ValueError):
            Billing(self.l)
        with (
            patch.dict(os.environ, RAZORPAY_KEY_ID="rzp_live_invalid"),
            self.assertRaises(ValueError),
        ):
            Billing(self.l)
