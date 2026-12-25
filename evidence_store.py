"""Local evidence records on MongoDB; files stay on the private filesystem.

User URLs are identifiers and are never fetched. Evidence bytes remain under
``root`` exactly as before; MongoDB stores only metadata and SHA-256 hashes.
Every document is scoped by ``tenant`` (the workspace owner chat id, or
``"owner"`` for the operator workspace).
"""

import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

FIELDS = (
    "Case title",
    "Original platform",
    "Original URL",
    "Suspected copy platform",
    "Suspected copy URL",
    "Original timestamps",
    "Suspected copy timestamps",
    "Observed similarities",
    "Ownership or authorization",
    "Additional notes",
)
OPTIONAL = {5, 6, 7, 8, 9}
LIMIT = 10 * 1024 * 1024


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def normalized(value):
    if len(value) > 2000 or re.search(r"[\s\\\x00-\x1f]", value):
        raise ValueError("Enter an HTTP or HTTPS URL.")
    u = urlsplit(value)
    h = u.hostname
    if (
        u.scheme not in ("http", "https")
        or not h
        or "." not in h
        or u.username is not None
    ):
        raise ValueError("Enter an HTTP or HTTPS URL with a hostname.")
    port = u.port
    path, query = u.path, u.query
    scheme = u.scheme
    if not port and h in (
        "instagram.com",
        "www.instagram.com",
        "m.instagram.com",
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
    ):
        scheme = "https"
        h = h.removeprefix("www.").removeprefix("m.")
        params = [
            (k, v)
            for k, v in parse_qsl(query, keep_blank_values=True)
            if not k.startswith("utm_") and k not in ("igsh", "si")
        ]
        if (
            h == "youtu.be"
            and re.fullmatch(r"/[\w-]+/?", path)
            and all(k != "v" for k, v in params)
        ):
            params.insert(0, ("v", path.strip("/")))
            h, path = "youtube.com", "/watch"
        if h == "instagram.com":
            path = path.rstrip("/")
        if (
            h == "youtube.com"
            and re.fullmatch(r"/(shorts|embed|live)/[\w-]+/?", path)
            and all(k != "v" for k, v in params)
        ):
            params.insert(0, ("v", path.rstrip("/").split("/")[-1]))
            path = "/watch"
        if h == "instagram.com":
            path = re.sub(r"^/(reel|reels|tv)/", "/p/", path)
        # Sort distinct keys only; preserve ordering of repeated values.
        params.sort(key=lambda item: item[0])
        query = urlencode(params)
    return urlunsplit(
        (scheme, h if port is None else f"{h}:{port}", path, query, u.fragment)
    )


def identity(value):
    """Content identity ignores viewing offsets, never the stored source URL."""
    canonical = normalized(value)
    u = urlsplit(canonical)
    if u.hostname == "youtube.com" and u.path == "/watch":
        params = parse_qsl(u.query, keep_blank_values=True)
        if sum(k == "v" for k, _ in params) == 1:
            return "youtube:" + next(v for k, v in params if k == "v")
    if u.hostname == "instagram.com" and re.fullmatch(r"/p/[\w-]+", u.path):
        return "instagram:" + u.path.split("/")[-1]
    return canonical


def validate(i, value):
    if not value.strip() and i not in OPTIONAL:
        raise ValueError("This field is required.")
    if len(value) > (2000 if i in (2, 4) else 600):
        raise ValueError("Please shorten this field.")
    if i in (2, 4):
        normalized(value)


class Store:
    """One tenant workspace: case/evidence metadata in MongoDB, files on disk."""

    def __init__(self, db, tenant, root):
        self.db = db
        self.tenant = str(tenant)
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.cases_c = db["cases"]
        self.evidence_c = db["evidence"]
        self.history_c = db["status_history"]
        self.monitors_c = db["monitors"]
        self.monitor_events_c = db["monitor_events"]
        self.meta_drafts_c = db["meta_drafts"]
        self.meta_fields_c = db["meta_fields"]
        self.meta_evidence_c = db["meta_evidence"]
        self.snapshots_c = db["instagram_snapshots"]
        self.ig_state_c = db["instagram_check_state"]
        self.kv_c = db["panel_settings"]
        self.counters_c = db["counters"]
        self.cases_c.create_index(
            [("tenant", 1), ("original", 1), ("copy", 1)], unique=True
        )
        self.cases_c.create_index([("tenant", 1), ("_seq", -1)])
        self.evidence_c.create_index([("tenant", 1), ("cid", 1)])
        self.history_c.create_index([("tenant", 1), ("cid", 1)])
        self.monitors_c.create_index([("tenant", 1), ("username", 1)], unique=True)
        self.monitor_events_c.create_index([("tenant", 1), ("_id", -1)])
        self.meta_fields_c.create_index(
            [("tenant", 1), ("cid", 1), ("position", 1)], unique=True
        )
        self.meta_evidence_c.create_index([("tenant", 1), ("cid", 1)])
        self.snapshots_c.create_index([("tenant", 1), ("account_id", 1), ("_id", -1)])

    def _next_seq(self, name):
        doc = self.counters_c.find_one_and_update(
            {"_id": f"{self.tenant}:{name}"},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return doc["seq"]

    def col(self, name):
        """Raw collection handle for internal collaborators (meta workflow)."""
        return self.db[name]

    # -- panel settings (key/value, JSON values stored natively) --
    def kv_get(self, key, default):
        doc = self.kv_c.find_one({"_id": f"{self.tenant}:{key}"})
        return doc["value"] if doc else default

    def kv_set(self, key, value):
        self.kv_c.update_one(
            {"_id": f"{self.tenant}:{key}"},
            {
                "$set": {"tenant": self.tenant, "key": key, "value": value},
                "$setOnInsert": {"_id": f"{self.tenant}:{key}"},
            },
            upsert=True,
        )

    # -- cases --
    def save(self, fields, cid=None):
        if len(fields) != len(FIELDS):
            raise ValueError("Incomplete form.")
        for i, v in enumerate(fields):
            validate(i, v)
        pair = normalized(fields[2]), normalized(fields[4])
        pair_identity = tuple(map(identity, pair))
        # Duplicate detection also reads legacy-shaped rows; a stored row
        # whose URLs no longer pass current validation must never poison
        # every later save: skip it for duplicate detection.
        for doc in self.cases_c.find(
            {"tenant": self.tenant}, {"_id": 1, "original": 1, "copy": 1}
        ):
            if doc["_id"] == cid:
                continue
            try:
                old_identity = (identity(doc["original"]), identity(doc["copy"]))
            except ValueError:
                continue
            if old_identity == pair_identity:
                return doc["_id"], False
        if cid:
            self.fields(cid)
        existing = self.cases_c.find_one(
            {"tenant": self.tenant, "original": pair[0], "copy": pair[1]}, {"_id": 1}
        )
        if existing and existing["_id"] != cid:
            return existing["_id"], False
        if cid:
            self.cases_c.update_one(
                {"_id": cid, "tenant": self.tenant},
                {"$set": {"original": pair[0], "copy": pair[1], "fields": list(fields)}},
            )
        else:
            cid = uuid4().hex
            try:
                self.cases_c.insert_one(
                    {
                        "_id": cid,
                        "tenant": self.tenant,
                        "original": pair[0],
                        "copy": pair[1],
                        "fields": list(fields),
                        "status": "Draft",
                        "created": now(),
                        "_seq": self._next_seq("cases"),
                    }
                )
            except DuplicateKeyError:
                raced = self.cases_c.find_one(
                    {"tenant": self.tenant, "original": pair[0], "copy": pair[1]},
                    {"_id": 1},
                )
                if raced:
                    return raced["_id"], False
                raise
        return cid, True

    def set_status(self, cid, status):
        if status not in (
            "Draft",
            "Evidence collection",
            "Ready for review",
            "Reviewed",
            "Archived",
        ):
            raise ValueError("Invalid status")
        self.fields(cid)
        self.cases_c.update_one(
            {"_id": cid, "tenant": self.tenant}, {"$set": {"status": status}}
        )
        self.history_c.insert_one(
            {"tenant": self.tenant, "cid": cid, "status": status, "changed": now()}
        )

    def fields(self, cid):
        doc = self.cases_c.find_one(
            {"_id": cid, "tenant": self.tenant}, {"fields": 1}
        )
        if not doc:
            raise ValueError("Case unavailable.")
        return list(doc["fields"])

    def search(self, term):
        term = term.strip().casefold()
        if not term or len(term) > 200:
            raise ValueError("Enter a search term up to 200 characters.")
        results = []
        for doc in self.cases_c.find({"tenant": self.tenant}).sort("_seq", -1):
            fields = list(doc["fields"])
            if term in " ".join([doc["_id"], *fields]).casefold():
                results.append((doc["_id"], fields[0]))
                if len(results) == 20:
                    break
        return results

    def delete_record(self, cid):
        self.fields(cid)
        # Keep evidence bytes on disk; never silently erase original files.
        self.history_c.delete_many({"tenant": self.tenant, "cid": cid})
        self.evidence_c.delete_many({"tenant": self.tenant, "cid": cid})
        self.cases_c.delete_one({"_id": cid, "tenant": self.tenant})

    # -- manual monitors --
    def observe(self, username, status, note=""):
        username = username.strip().lstrip("@").lower()
        if (
            not re.fullmatch(r"[a-z0-9._]{1,30}", username)
            or status not in ("ACTIVE", "UNAVAILABLE", "UNKNOWN")
            or len(note) > 600
        ):
            raise ValueError("Invalid observation")
        stamp = now()
        self.monitors_c.update_one(
            {"tenant": self.tenant, "username": username},
            {
                "$set": {"status": status, "observed": stamp, "note": note},
                "$setOnInsert": {"tenant": self.tenant, "username": username},
            },
            upsert=True,
        )
        self.monitor_events_c.insert_one(
            {
                "tenant": self.tenant,
                "username": username,
                "status": status,
                "observed": stamp,
                "note": note,
            }
        )

    def remove_monitor(self, username):
        username = username.strip().lstrip("@").lower()
        if not re.fullmatch(r"[a-z0-9._]{1,30}", username):
            raise ValueError("Invalid username")
        result = self.monitors_c.delete_one(
            {"tenant": self.tenant, "username": username}
        )
        return bool(result.deleted_count)

    def monitor_exists(self, username):
        return bool(
            self.monitors_c.find_one(
                {"tenant": self.tenant, "username": username}, {"_id": 1}
            )
        )

    def list_monitors(self, offset=0, limit=21):
        rows = (
            self.monitors_c.find({"tenant": self.tenant})
            .sort("username", 1)
            .skip(offset)
            .limit(limit)
        )
        return [(d["username"], d["status"], d["observed"]) for d in rows]

    def list_monitor_events(self, offset=0, limit=21):
        rows = (
            self.monitor_events_c.find({"tenant": self.tenant})
            .sort("_id", -1)
            .skip(offset)
            .limit(limit)
        )
        return [(d["username"], d["status"], d["observed"]) for d in rows]

    def monitor_counts(self):
        counts = {}
        for doc in self.monitors_c.find({"tenant": self.tenant}, {"status": 1}):
            counts[doc["status"]] = counts.get(doc["status"], 0) + 1
        return counts

    def earliest_activity(self):
        """Oldest ISO timestamp across cases, monitor events, meta drafts."""
        candidates = []
        for coll, field in (
            (self.cases_c, "created"),
            (self.monitor_events_c, "observed"),
            (self.meta_drafts_c, "created"),
        ):
            doc = coll.find_one(
                {"tenant": self.tenant, field: {"$exists": True, "$ne": None}},
                {field: 1},
                sort=[(field, 1)],
            )
            if doc:
                candidates.append(doc[field])
        return min(candidates) if candidates else None

    def counts(self):
        """(monitors, cases, evidence attachments) for quota checks."""
        return (
            self.monitors_c.count_documents({"tenant": self.tenant}),
            self.cases_c.count_documents({"tenant": self.tenant}),
            self.evidence_c.count_documents({"tenant": self.tenant}),
        )

    def dashboard(self):
        by_status = {}
        for doc in self.cases_c.find({"tenant": self.tenant}, {"status": 1}):
            by_status[doc.get("status")] = by_status.get(doc.get("status"), 0) + 1
        cases = [(status, by_status[status]) for status in sorted(by_status)]
        attachments = self.evidence_c.count_documents({"tenant": self.tenant})
        monitors = self.list_monitors(limit=10**9)
        return cases, attachments, monitors

    # -- case listing / exports --
    def list_case_ids(self, offset=0, limit=9):
        rows = (
            self.cases_c.find({"tenant": self.tenant}, {"_id": 1})
            .sort("_seq", -1)
            .skip(offset)
            .limit(limit)
        )
        return [d["_id"] for d in rows]

    def evidence_index(self, cid):
        """(name, received, bytes, sha256) per attachment, oldest first."""
        self.fields(cid)
        return [row[:4] for row in self._evidence_rows(cid)]

    # -- evidence files --
    def _evidence_rows(self, cid, collection=None):
        coll = collection if collection is not None else self.evidence_c
        rows = coll.find({"tenant": self.tenant, "cid": cid}).sort("_id", 1)
        return [
            (d["name"], d["received"], d["bytes"], d["sha256"], d["path"]) for d in rows
        ]

    def package(self, cid, draft):
        self.fields(cid)
        if not re.fullmatch(r"[0-9a-f]{32}", cid):
            raise ValueError("Invalid case identifier")
        rows = self._evidence_rows(cid)
        if sum(row[2] for row in rows) > 40 * 1024 * 1024:
            raise ValueError("Package exceeds 40 MiB")
        manifest = []
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("draft.txt", draft.encode("utf-8"))
            for name, received, size, digest, path in rows:
                if not re.fullmatch(r"[0-9a-f]{32}\.(png|jpg|jpeg|pdf|mp4|txt)", path):
                    raise ValueError("Invalid stored path")
                root = (self.root / cid).resolve()
                file = (root / path).resolve()
                if root.parent != self.root.resolve() or not file.is_relative_to(root) or not file.is_file() or file.stat().st_size != size:
                    raise ValueError("Evidence unavailable")
                data = file.read_bytes()
                if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError("Evidence integrity check failed")
                archive.writestr("evidence/" + path, data)
                manifest.append(
                    {
                        "original_name": name,
                        "file": "evidence/" + path,
                        "received_utc": received,
                        "bytes": size,
                        "sha256": digest,
                    }
                )
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "case_id": cid,
                        "notice": "Hashes verify bytes, not ownership or authenticity.",
                        "attachments": manifest,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            )
        return output.getvalue()

    def attach(self, cid, name, data, *, meta=False):
        if meta:
            if not self.meta_drafts_c.find_one(
                {"_id": cid, "tenant": self.tenant}, {"_id": 1}
            ):
                raise ValueError("Meta draft unavailable.")
        else:
            self.fields(cid)
        if (
            not name
            or len(name) > 240
            or name.endswith((" ", "."))
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        ):
            raise ValueError("Unsafe filename.")
        ext = Path(name).suffix.lower()
        signatures = {
            ".png": b"\x89PNG\r\n\x1a\n",
            ".jpg": b"\xff\xd8\xff",
            ".jpeg": b"\xff\xd8\xff",
            ".pdf": b"%PDF-",
        }
        valid = ext in signatures and data.startswith(signatures[ext])
        if ext == ".mp4":
            valid = data[4:8] == b"ftyp"
        if ext == ".txt":
            try:
                valid = "\0" not in data.decode("utf-8")
            except UnicodeError:
                valid = False
        if not valid or not 0 < len(data) <= LIMIT:
            raise ValueError("Use JPG, PNG, PDF, MP4 or UTF-8 TXT, up to 10 MiB.")
        eid = uuid4().hex
        dest = self.root / cid / (eid + ext)
        if not re.fullmatch(r"[0-9a-f]{32}", cid) or dest.parent.resolve().parent != self.root.resolve():
            raise ValueError("Invalid evidence folder")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as f:
            try:
                f.write(data)
                f.flush()
            except Exception:
                f.close()
                dest.unlink()
                raise
        try:
            coll = self.meta_evidence_c if meta else self.evidence_c
            coll.insert_one(
                {
                    "_id": eid,
                    "tenant": self.tenant,
                    "cid": cid,
                    "name": name,
                    "received": now(),
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "path": dest.name,
                }
            )
        except Exception:
            dest.unlink()
            raise

    def draft(self, cid, zone):
        fields = self.fields(cid)
        rows = self._evidence_rows(cid)
        inventory = [f"{n} | {d} | {b} bytes | SHA-256 {h}" for n, d, b, h, _ in rows]
        missing = [label for label, value in zip(FIELDS, fields) if not value]
        return "\n".join(
            [
                "DRAFT — FOR MANUAL REVIEW ONLY",
                f"Case {cid}",
                f"Generated {datetime.now(zone).isoformat(timespec='seconds')}",
                "Ownership supplied; unverified"
                if fields[8]
                else "INCOMPLETE — ownership or authorization missing",
                "User-provided assertions and observations (unverified)",
                *(f"{k}: {v or '[not provided]'}" for k, v in zip(FIELDS, fields)),
                "Documented file receipts",
                *(inventory or ["No attachments recorded."]),
                "Hashes establish integrity, not ownership or authenticity.",
                "Missing information: " + (", ".join(missing) or "No blank fields"),
                "Manual review checklist",
                "[ ] Verify URLs and timestamps.",
                "[ ] Verify ownership and permissions.",
                "[ ] Compare the sources and check evidence hashes.",
            ]
        )

    # -- Instagram linked-account state (owner workspace) --
    def ig_state(self):
        doc = self.ig_state_c.find_one({"_id": self.tenant})
        if not doc:
            return (None, 0, None, None)
        return (
            doc.get("next_due"),
            doc.get("failures", 0),
            doc.get("last_result"),
            doc.get("last_checked"),
        )

    def ig_set_state(self, **fields):
        self.ig_state_c.update_one(
            {"_id": self.tenant},
            {"$set": fields, "$setOnInsert": {"_id": self.tenant, "tenant": self.tenant}},
            upsert=True,
        )

    def ig_latest_snapshot(self, account_id=None):
        query = {"tenant": self.tenant}
        if account_id:
            query["account_id"] = account_id
        doc = self.snapshots_c.find_one(query, sort=[("_id", -1)])
        if not doc:
            return None
        return (
            doc["username"],
            doc.get("followers"),
            doc.get("following"),
            doc.get("posts"),
            doc.get("biography"),
        )

    def ig_summary(self):
        doc = self.snapshots_c.find_one({"tenant": self.tenant}, sort=[("_id", -1)])
        if not doc:
            return None
        return (
            doc["observed"],
            doc["username"],
            doc.get("followers"),
            doc.get("following"),
            doc.get("posts"),
        )

    def ig_snapshots(self, limit=15):
        """(observed, username, followers, following, posts), newest first."""
        rows = (
            self.snapshots_c.find({"tenant": self.tenant})
            .sort("_id", -1)
            .limit(limit)
        )
        return [
            (
                d["observed"],
                d["username"],
                d.get("followers"),
                d.get("following"),
                d.get("posts"),
            )
            for d in rows
        ]

    def ig_add_snapshot(self, observed, account_id, username, followers, following, posts, biography):
        self.snapshots_c.insert_one(
            {
                "tenant": self.tenant,
                "observed": observed,
                "account_id": account_id,
                "username": username,
                "followers": followers,
                "following": following,
                "posts": posts,
                "biography": biography,
            }
        )
