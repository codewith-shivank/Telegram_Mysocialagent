import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from evidence_store import Store
from membership import Ledger, now
from portal import create_app
from tests.mongo_fixture import drop_database, fresh_database
from workers import deliver, run_jobs


class Channels(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.mongo_client, self.db = fresh_database()
        self.addCleanup(drop_database, self.mongo_client, self.db)
        self.l = Ledger(self.db)
        self.l.register(43)
        self.env = patch.dict(
            os.environ,
            {
                "SystemRoot": os.getenv("SystemRoot", ""),
                "PUBLIC_LAUNCH_APPROVED": "true",
                "IG_DM_ENABLED": "true",
                "META_VERIFY_TOKEN": "verify",
                "META_APP_SECRET": "fixture",
                "IG_DM_TOKEN": "fixture",
                "IG_DM_ACCOUNT": "123",
                "TELEGRAM_USERNAME": "ExampleBot",
                "WHATSAPP_PHONE_ID": "456",
                "WHATSAPP_TO_43": "1234567890",
                "WHATSAPP_TOKEN": "fixture",
                "WHATSAPP_TEMPLATE": "changed",
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    async def test_inbound_dm_replay_and_authentication(self):
        app = create_app(self.l)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://example.org"
        ) as c:
            endpoint = "/hooks/instagram"
            r = await c.get(
                endpoint,
                params={
                    "hub.mode": "subscribe",
                    "hub.challenge": "abc",
                    "hub.verify_token": "verify",
                },
            )
            self.assertEqual(r.text, "abc")
            message = {
                "message": {"text": "Monitor", "mid": "unique"},
                "sender": {"id": "456"},
                "recipient": {"id": "123"},
                "timestamp": now() * 1000,
            }
            raw = json.dumps(
                {"object": "instagram", "entry": [{"id": "123", "messaging": [message]}]}
            ).encode()
            self.assertEqual((await c.post(endpoint, content=raw)).status_code, 403)
            signature = "sha256=" + hmac.new(b"fixture", raw, hashlib.sha256).hexdigest()
            with patch.object(
                httpx.AsyncHTTPTransport,
                "handle_async_request",
                return_value=httpx.Response(200, json={"message_id": "abc"}),
            ) as api:
                for _ in range(2):
                    response = await c.post(
                        endpoint, content=raw, headers={"X-Hub-Signature-256": signature}
                    )
                    self.assertEqual(response.status_code, 200)
                api.assert_awaited_once()
                self.assertIn("start=dm", api.await_args.args[0].content.decode())

    async def test_whatsapp_consent_and_quota(self):
        with patch.object(
            httpx.AsyncHTTPTransport,
            "handle_async_request",
            return_value=httpx.Response(200, json={"messages": [{}]}),
        ) as api:
            self.l.grant(43, "Premium", 30, "test")
            for flag in (0, 1):
                self.l.update_member(43, wa=flag)
                self.l.enqueue(43, "Posts changed", "wa")
                await deliver(self.l, AsyncMock(), 1)
            api.assert_awaited_once()
            self.l.revoke_grants(43)
            self.l.enqueue(43, "More changes", "wa")
            await deliver(self.l, AsyncMock(), 1)
            api.assert_awaited_once()

    async def test_workers_and_health(self):
        root = Path(self.folder.name)
        store = Store(self.db, "main", root / "evidence")
        job = asyncio.create_task(run_jobs(self.l, AsyncMock(), 43, self.db, store.root))
        try:
            for _ in range(50):
                if self.l.health_c.count_documents({}) == 3:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(self.l.health_c.count_documents({}), 3)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(self.l)),
                base_url="https://example.org",
            ) as c:
                self.assertEqual((await c.get("/health")).status_code, 200)
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
