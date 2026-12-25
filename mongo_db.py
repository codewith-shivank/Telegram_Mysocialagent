"""MongoDB connection and export helpers.

MongoDB is the only active application database. The connection URI is read
from ``MONGODB_URI`` and the database name from ``MONGODB_DB``; neither the
URI nor credentials are ever logged or printed. There is no SQLite fallback:
a missing or unreachable MongoDB fails fast with an actionable message.
"""

import io
import json
import os
import zipfile
from datetime import datetime

from bson import ObjectId
from pymongo import MongoClient
from pymongo.errors import PyMongoError

WORKSPACE_COLLECTIONS = (
    "cases",
    "evidence",
    "status_history",
    "monitors",
    "monitor_events",
    "meta_drafts",
    "meta_fields",
    "meta_evidence",
    "instagram_snapshots",
    "instagram_check_state",
    "watches",
    "watch_events",
    "watch_channels",
    "panel_settings",
)


class MongoUnavailable(RuntimeError):
    """MongoDB is not configured or not reachable. Safe to show to an operator."""


def database_name():
    return os.getenv("MONGODB_DB", "mysocialagent").strip() or "mysocialagent"


def get_client():
    uri = os.getenv("MONGODB_URI", "").strip()
    if not uri:
        raise MongoUnavailable(
            "MONGODB_URI is not set. MongoDB is the only active database; "
            "set MONGODB_URI in the environment (see .env.telegram.example)."
        )
    return MongoClient(
        uri,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        socketTimeoutMS=10000,
        appname="mysocialagent",
    )


def ping_client(client):
    try:
        client.admin.command("ping")
        return True
    except PyMongoError:
        return False


def get_database():
    """Connect and verify reachability; raise MongoUnavailable otherwise."""
    client = get_client()
    if not ping_client(client):
        client.close()
        raise MongoUnavailable(
            "MongoDB is unavailable. Check that the server is running and "
            "MONGODB_URI points to a reachable instance."
        )
    return client[database_name()]


def tenant_database_name(base_name, tenant_id):
    return f"{base_name}__t_{tenant_id}"


def _jsonable(value):
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, bytes):
        return {"__bytes_hex__": value.hex()}
    return value


def _dump_collection(archive, prefix, collection, query=None):
    lines = []
    for doc in collection.find(query or {}):
        lines.append(json.dumps(_jsonable(doc), ensure_ascii=False, default=str))
    archive.writestr(prefix + ".jsonl", ("\n".join(lines) + "\n") if lines else "")


def export_tenant_zip(db, tenant):
    """Export one workspace's documents as a zip of JSONL files."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in WORKSPACE_COLLECTIONS:
            if name in db.list_collection_names():
                _dump_collection(archive, name, db[name], {"tenant": str(tenant)})
    return output.getvalue()


def export_cluster_zip(client, base_name, tenant=None):
    """Export the application database plus per-tenant databases.

    With ``tenant`` set, only that tenant's workspace documents are included.
    """
    output = io.BytesIO()
    names = [n for n in client.list_database_names() if n == base_name or n.startswith(base_name + "__t_")]
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in names:
            database = client[name]
            for coll_name in database.list_collection_names():
                if coll_name.startswith("system."):
                    continue
                query = None
                if tenant is not None and name == base_name and coll_name in WORKSPACE_COLLECTIONS:
                    query = {"tenant": str(tenant)}
                _dump_collection(archive, f"{name}/{coll_name}", database[coll_name], query)
    return output.getvalue()
