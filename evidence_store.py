"""Local evidence records. User URLs are identifiers and are never fetched."""

import hashlib
import io
import json
import re
import sqlite3
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from watches import migrate_workspace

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
APP_ID = 0x45564944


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
    def __init__(self, db, root):
        self.root = Path(root)
        db = Path(db)
        db.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db)
        c = self.conn
        c.execute("PRAGMA foreign_keys=ON")
        ident = c.execute("PRAGMA application_id").fetchone()[0]
        version = c.execute("PRAGMA user_version").fetchone()[0]
        if (
            ident == 0
            and version == 0
            and not c.execute("SELECT 1 FROM sqlite_master").fetchone()
        ):
            c.executescript(f"""BEGIN;
                CREATE TABLE cases(id TEXT PRIMARY KEY, original TEXT, copy TEXT, fields TEXT, created TEXT,
                                   UNIQUE(original,copy));
                CREATE TABLE evidence(id TEXT PRIMARY KEY, cid TEXT REFERENCES cases(id), name TEXT,
                                      received TEXT, bytes INTEGER, sha256 TEXT, path TEXT);
                CREATE INDEX evidence_case ON evidence(cid);
                PRAGMA application_id={APP_ID}; PRAGMA user_version=1; COMMIT;""")
        elif ident != APP_ID or version not in (1, 2, 3, 4):
            c.close()
            raise ValueError("Unrecognized database or schema version.")
        version = c.execute("PRAGMA user_version").fetchone()[0]
        if version == 1:
            c.executescript("""BEGIN;
                ALTER TABLE cases ADD COLUMN status TEXT NOT NULL DEFAULT 'Draft';
                CREATE TABLE status_history(id INTEGER PRIMARY KEY, cid TEXT NOT NULL REFERENCES cases(id), status TEXT NOT NULL, changed TEXT NOT NULL);
                CREATE TABLE monitors(username TEXT PRIMARY KEY, status TEXT NOT NULL, observed TEXT NOT NULL, note TEXT NOT NULL);
                CREATE TABLE monitor_events(id INTEGER PRIMARY KEY, username TEXT NOT NULL, status TEXT NOT NULL, observed TEXT NOT NULL, note TEXT NOT NULL);
                PRAGMA user_version=2; COMMIT;""")
        if c.execute("PRAGMA user_version").fetchone()[0] == 2:
            c.executescript("""BEGIN;
                CREATE TABLE meta_drafts(id TEXT PRIMARY KEY, created TEXT NOT NULL, state TEXT NOT NULL);
                CREATE TABLE meta_fields(id INTEGER PRIMARY KEY, cid TEXT NOT NULL REFERENCES meta_drafts(id), position INTEGER NOT NULL, label TEXT NOT NULL, required INTEGER NOT NULL, max_length INTEGER, answer TEXT, UNIQUE(cid,position));
                CREATE TABLE meta_evidence(id TEXT PRIMARY KEY, cid TEXT NOT NULL REFERENCES meta_drafts(id), name TEXT NOT NULL, received TEXT NOT NULL, bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, path TEXT NOT NULL);
                PRAGMA user_version=3; COMMIT;""")
        if c.execute("PRAGMA user_version").fetchone()[0] == 3:
            c.executescript("""BEGIN;
                CREATE TABLE instagram_snapshots(id INTEGER PRIMARY KEY, observed TEXT NOT NULL, account_id TEXT NOT NULL, username TEXT NOT NULL, followers INTEGER, following INTEGER, posts INTEGER, biography TEXT);
                CREATE TABLE instagram_check_state(id INTEGER PRIMARY KEY CHECK(id=1), next_due TEXT, failures INTEGER NOT NULL DEFAULT 0, last_result TEXT, last_checked TEXT);
                INSERT INTO instagram_check_state(id) VALUES(1);
                PRAGMA user_version=4; COMMIT;""")
        migrate_workspace(c)

    def save(self, fields, cid=None):
        if len(fields) != len(FIELDS):
            raise ValueError("Incomplete form.")
        for i, v in enumerate(fields):
            validate(i, v)
        pair = normalized(fields[2]), normalized(fields[4])
        pair_identity = tuple(map(identity, pair))
        with self.conn as c:
            # Read legacy v1 URL keys too; no destructive migration is needed.
            # A legacy row whose URLs no longer pass current validation must
            # never poison every later save: skip it for duplicate detection.
            for old_id, original, copy in c.execute(
                "SELECT id,original,copy FROM cases"
            ):
                if old_id == cid:
                    continue
                try:
                    old_identity = (identity(original), identity(copy))
                except ValueError:
                    continue
                if old_identity == pair_identity:
                    return old_id, False
            if cid:
                self.fields(cid)
            existing = c.execute(
                "SELECT id FROM cases WHERE original=? AND copy=?", pair
            ).fetchone()
            if existing and existing[0] != cid:
                return existing[0], False
            if cid:
                c.execute(
                    "UPDATE cases SET original=?,copy=?,fields=? WHERE id=?",
                    (*pair, json.dumps(fields), cid),
                )
            else:
                cid = uuid4().hex
                c.execute(
                    "INSERT INTO cases(id,original,copy,fields,created) VALUES(?,?,?,?,?)",
                    (cid, *pair, json.dumps(fields), now()),
                )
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
        with self.conn as c:
            c.execute("UPDATE cases SET status=? WHERE id=?", (status, cid))
            c.execute(
                "INSERT INTO status_history(cid,status,changed) VALUES(?,?,?)",
                (cid, status, now()),
            )

    def observe(self, username, status, note=""):
        username = username.strip().lstrip("@").lower()
        if (
            not re.fullmatch(r"[a-z0-9._]{1,30}", username)
            or status not in ("ACTIVE", "UNAVAILABLE", "UNKNOWN")
            or len(note) > 600
        ):
            raise ValueError("Invalid observation")
        stamp = now()
        with self.conn as c:
            c.execute(
                "INSERT INTO monitors VALUES(?,?,?,?) ON CONFLICT(username) DO UPDATE SET status=excluded.status,observed=excluded.observed,note=excluded.note",
                (username, status, stamp, note),
            )
            c.execute(
                "INSERT INTO monitor_events(username,status,observed,note) VALUES(?,?,?,?)",
                (username, status, stamp, note),
            )

    def dashboard(self):
        cases = self.conn.execute(
            "SELECT status,count(*) FROM cases GROUP BY status ORDER BY status"
        ).fetchall()
        attachments = self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0]
        monitors = self.conn.execute(
            "SELECT username,status,observed FROM monitors ORDER BY username"
        ).fetchall()
        return cases, attachments, monitors

    def remove_monitor(self, username):
        username = username.strip().lstrip("@").lower()
        if not re.fullmatch(r"[a-z0-9._]{1,30}", username):
            raise ValueError("Invalid username")
        with self.conn as c:
            return bool(
                c.execute("DELETE FROM monitors WHERE username=?", (username,)).rowcount
            )

    def fields(self, cid):
        row = self.conn.execute(
            "SELECT fields FROM cases WHERE id=?", (cid,)
        ).fetchone()
        if not row:
            raise ValueError("Case unavailable.")
        return json.loads(row[0])

    def search(self, term):
        term = term.strip().casefold()
        if not term or len(term) > 200:
            raise ValueError("Enter a search term up to 200 characters.")
        results = []
        for cid, raw in self.conn.execute("SELECT id,fields FROM cases ORDER BY rowid DESC"):
            fields = json.loads(raw)
            if term in " ".join([cid, *fields]).casefold():
                results.append((cid, fields[0]))
                if len(results) == 20:
                    break
        return results

    def delete_record(self, cid):
        self.fields(cid)
        # Keep evidence bytes on disk; never silently erase original files.
        with self.conn as c:
            c.execute("DELETE FROM status_history WHERE cid=?", (cid,))
            c.execute("DELETE FROM evidence WHERE cid=?", (cid,))
            c.execute("DELETE FROM cases WHERE id=?", (cid,))

    def package(self, cid, draft):
        self.fields(cid)
        if not re.fullmatch(r"[0-9a-f]{32}", cid):
            raise ValueError("Invalid case identifier")
        rows = self.conn.execute(
            "SELECT name,received,bytes,sha256,path FROM evidence WHERE cid=? ORDER BY rowid",
            (cid,),
        ).fetchall()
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
            if not self.conn.execute(
                "SELECT 1 FROM meta_drafts WHERE id=?", (cid,)
            ).fetchone():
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
        if not re.fullmatch(r'[0-9a-f]{32}', cid) or dest.parent.resolve().parent != self.root.resolve():
            raise ValueError('Invalid evidence folder')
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
            with self.conn as c:
                c.execute(
                    "INSERT INTO "
                    + ("meta_evidence" if meta else "evidence")
                    + " VALUES(?,?,?,?,?,?,?)",
                    (
                        eid,
                        cid,
                        name,
                        now(),
                        len(data),
                        hashlib.sha256(data).hexdigest(),
                        dest.name,
                    ),
                )
        except Exception:
            dest.unlink()
            raise

    def draft(self, cid, zone):
        fields = self.fields(cid)
        rows = self.conn.execute(
            "SELECT name,received,bytes,sha256 FROM evidence WHERE cid=? ORDER BY rowid",
            (cid,),
        )
        inventory = [f"{n} | {d} | {b} bytes | SHA-256 {h}" for n, d, b, h in rows]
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
