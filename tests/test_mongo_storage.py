"""Targeted MongoDB storage checks: failure modes, fresh startup, indexes,
and tenant separation. Runs against the isolated fixture database only."""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pymongo.errors import DuplicateKeyError

from billing import Billing
from evidence_store import Store
from membership import Ledger
from mongo_db import MongoUnavailable, database_name, get_database, tenant_database_name
from tenants import TenantManager
from tests.mongo_fixture import drop_database, fresh_database
from watches import add_watch, parse_target

VALUES = [
    "Test case",
    "YouTube",
    "https://youtu.be/abc?t=15",
    "Instagram",
    "https://www.instagram.com/reel/A1/?igsh=abc",
    "",
    "",
    "Same opening sequence",
    "",
    "",
]


class MongoStorage(unittest.TestCase):
    def setUp(self):
        self.mongo_client, self.db = fresh_database()
        self.addCleanup(drop_database, self.mongo_client, self.db)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.db, "main", self.root / "evidence")

    def test_missing_uri_fails_fast_without_leaking(self):
        out = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(out), \
            contextlib.redirect_stderr(out):
            with self.assertRaises(MongoUnavailable):
                get_database()
        text = out.getvalue()
        self.assertNotIn("mongodb://", text)
        self.assertNotIn("MONGODB_URI=", text)

    def test_unreachable_server_fails_fast(self):
        env = {"MONGODB_URI": "mongodb://127.0.0.1:1", "MONGODB_DB": "mysocialagent_sandbox_probe"}
        out = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out):
            with self.assertRaises(MongoUnavailable):
                get_database()
        # The URI itself must never be printed.
        self.assertNotIn("127.0.0.1:1", out.getvalue())

    def test_fresh_startup_seeds_defaults_and_sandbox_rail(self):
        ledger = Ledger(self.db)
        plan_ids = {d["_id"] for d in ledger.plans_c.find({}, {"_id": 1})}
        self.assertTrue({"Basic", "Pro", "Premium"} <= plan_ids)
        quota_ids = {d["_id"] for d in ledger.quotas_c.find({}, {"_id": 1})}
        self.assertIn("Basic", quota_ids)
        # Test-mode billing rail: sandbox-named DB allowed, other names refused.
        with patch.dict(os.environ, {"PAYMENTS_MODE": "test", "RAZORPAY_ENABLED": "false",
                                     "STARS_ENABLED": "false", "CRYPTO_ENABLED": "false"}, clear=True):
            Billing(ledger)  # fixture database name contains "sandbox"
            prod_db = self.db.client["mysocialagent_prodlike"]
            self.addCleanup(lambda: self.db.client.drop_database("mysocialagent_prodlike"))
            with self.assertRaises(ValueError):
                Billing(Ledger(prod_db))

    def test_database_name_default_and_config(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(database_name(), "mysocialagent")
        with patch.dict(os.environ, {"MONGODB_DB": "mysocialagent_sandbox"}, clear=True):
            self.assertEqual(database_name(), "mysocialagent_sandbox")
        self.assertEqual(tenant_database_name("mysocialagent", "acme"), "mysocialagent__t_acme")

    def test_tenant_namespaces_are_separated_in_one_database(self):
        cid, created = self.store.save(VALUES)
        self.assertTrue(created)
        other = Store(self.db, "user:43", self.store.root)
        self.assertEqual(other.cases_c.count_documents({"tenant": "user:43"}), 0)
        with self.assertRaises(ValueError):
            other.fields(cid)
        # Each tenant gets its own user-facing watch numbering.
        main_id, _ = add_watch(self.db, "main", parse_target("https://example.com/a"), 900, now_ts=1000)
        user_id, _ = add_watch(self.db, "user:43", parse_target("https://example.com/a"), 900, now_ts=1000)
        self.assertEqual((main_id, user_id), (1, 1))

    def test_per_tenant_databases_are_isolated(self):
        ledger = Ledger(self.db)
        tm = TenantManager(ledger, self.root)
        tm.provision("alpha", 42, "Alpha", "Basic", "token-alpha-00001", "AlphaBot", 1001)
        tm.provision("beta", 42, "Beta", "Basic", "token-beta-00002", "BetaBot", 1002)
        alpha = tm.tenant_store("alpha")
        beta = tm.tenant_store("beta")
        cid, _ = alpha.save(VALUES)
        self.assertEqual(alpha.fields(cid), VALUES)
        with self.assertRaises(ValueError):
            beta.fields(cid)
        self.assertNotEqual(tm.tenant_db("alpha").name, tm.tenant_db("beta").name)

    def test_unique_indexes_enforced(self):
        cid, _ = self.store.save(VALUES)
        doc = self.store.cases_c.find_one({"_id": cid})
        with self.assertRaises(DuplicateKeyError):
            self.store.cases_c.insert_one(
                {
                    "_id": "duplicate-case",
                    "tenant": doc["tenant"],
                    "original": doc["original"],
                    "copy": doc["copy"],
                    "fields": VALUES,
                    "status": "Draft",
                }
            )
        ledger = Ledger(self.db)
        ledger.register(43)
        ledger.grant(43, "Pro", 30, "source-once")
        with self.assertRaises(DuplicateKeyError):
            ledger.grants_c.insert_one(
                {"id": 9999, "uid": 43, "tier": "Pro", "start": 0, "stop": 1,
                 "source": "source-once", "void": 0}
            )
        ledger.enqueue(43, "one", "notice", tag="tg:once:1")
        with self.assertRaises(DuplicateKeyError):
            ledger.queue_c.insert_one(
                {"_id": 9999, "id": 9999, "uid": 43, "body": "two", "kind": "notice",
                 "priority": 0, "due": 0, "attempts": 0, "done": 0, "tag": "tg:once:1"}
            )

    def test_no_sqlite_files_created(self):
        root = self.store.root
        leftovers = [p for p in root.rglob("*") if p.suffix in (".db", ".sqlite", ".sqlite3")]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
