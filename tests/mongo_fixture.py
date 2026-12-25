"""Isolated MongoDB fixture for tests.

Tests must never touch a production database. Preference order:

1. A real MongoDB named by ``MONGODB_URI`` with a dedicated throwaway
   database (name contains ``sandbox``), dropped after each test. This is
   what CI uses; subprocess-based CLI tests share the same server.
2. mongomock (``pip install -r requirements-dev.txt``) — fully in-memory,
   used when ``MONGODB_URI`` is not set.

If neither is available the fixture fails loudly instead of silently
falling back to anything else.
"""

import os
import uuid


def fresh_database():
    """Return ``(client, database)`` for one isolated test database."""
    uri = os.getenv("MONGODB_URI", "").strip()
    if uri:
        from pymongo import MongoClient

        client = MongoClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
        name = f"mysocialagent_sandbox_test_{uuid.uuid4().hex[:12]}"
        return client, client[name]
    try:
        import mongomock

        client = mongomock.MongoClient()
        return client, client["mysocialagent_sandbox_test"]
    except ImportError:
        pass
    raise RuntimeError(
        "Tests require MONGODB_URI pointing at a dedicated local test MongoDB "
        "or mongomock (pip install -r requirements-dev.txt)."
    )


def drop_database(client, database):
    try:
        client.drop_database(database.name)
    except Exception:  # noqa: BLE001 - cleanup only
        pass
    try:
        client.close()
    except Exception:  # noqa: BLE001 - cleanup only
        pass
