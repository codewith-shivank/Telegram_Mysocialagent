"""Workspace-scoped watch targets, normalization, migrations, and 2-step state machine."""

import json
import re
import time
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

PLATFORMS = {
    "instagram": ("Instagram", ("profile", "post", "reel", "story")),
    "youtube": ("YouTube", ("channel", "video")),
    "reddit": ("Reddit", ("post",)),
    "facebook": ("Facebook", ("page", "post")),
    "tiktok": ("TikTok", ("profile", "video")),
    "web": ("Web Page", ("page",)),
    "whatsapp_presence": ("WhatsApp Number", ("number",)),
}

TRIAL_PLATFORMS = {"instagram", "tiktok", "facebook"}

TARGET_TYPE_LABELS = {
    "profile": "Profile",
    "post": "Post",
    "reel": "Reel",
    "story": "Story",
    "channel": "Channel",
    "video": "Video",
    "page": "Page / Article",
    "number": "WhatsApp Number",
}


def utc_str(ts):
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def local_str(ts, zone=UTC):
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, UTC).astimezone(zone).strftime("%Y-%m-%d %H:%M %Z")


def duration_str(seconds):
    seconds = max(0, int(seconds or 0))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    if seconds < 86400:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
    return f"{seconds // 86400}d {(seconds % 86400) // 3600}h"


def migrate_workspace(conn):
    """Versioned, repeatable migrations for workspace watch tables."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations(
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at INTEGER NOT NULL
        )"""
    )
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    now_ts = int(time.time())
    if 1 not in applied:
        conn.executescript(
            """BEGIN;
            CREATE TABLE IF NOT EXISTS watches(
                id INTEGER PRIMARY KEY,
                platform TEXT NOT NULL,
                target_type TEXT NOT NULL,
                handle_or_url TEXT NOT NULL,
                canonical_key TEXT NOT NULL UNIQUE,
                display_label TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'scheduled',
                status TEXT NOT NULL DEFAULT 'PENDING',
                latest_result TEXT NOT NULL DEFAULT 'PENDING',
                consecutive_kind TEXT,
                consecutive_count INTEGER NOT NULL DEFAULT 0,
                state_since INTEGER NOT NULL,
                last_attempt INTEGER,
                last_success INTEGER,
                next_due INTEGER,
                interval_sec INTEGER NOT NULL DEFAULT 3600,
                failures INTEGER NOT NULL DEFAULT 0,
                latency_ms INTEGER,
                paused INTEGER NOT NULL DEFAULT 0,
                expiry_paused INTEGER NOT NULL DEFAULT 0,
                removed INTEGER NOT NULL DEFAULT 0,
                trial_eligible INTEGER NOT NULL DEFAULT 0,
                meta_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS watch_events(
                id INTEGER PRIMARY KEY,
                watch_id INTEGER REFERENCES watches(id),
                event_type TEXT NOT NULL,
                from_state TEXT,
                to_state TEXT NOT NULL,
                duration_sec INTEGER NOT NULL DEFAULT 0,
                occurred_at INTEGER NOT NULL,
                summary TEXT NOT NULL,
                source TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS watch_channels(
                id INTEGER PRIMARY KEY CHECK(id=1),
                master_enabled INTEGER NOT NULL DEFAULT 1,
                removed_enabled INTEGER NOT NULL DEFAULT 1,
                recovered_enabled INTEGER NOT NULL DEFAULT 1,
                telegram_enabled INTEGER NOT NULL DEFAULT 1,
                discord_enabled INTEGER NOT NULL DEFAULT 0,
                whatsapp_enabled INTEGER NOT NULL DEFAULT 0
            );
            INSERT OR IGNORE INTO watch_channels(id) VALUES(1);
            COMMIT;"""
        )
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations VALUES(1, 'watches_v1', ?)", (now_ts,)
        )
    if 2 not in applied:
        conn.executescript(
            """BEGIN;
            CREATE INDEX IF NOT EXISTS idx_watches_due ON watches(removed, paused, expiry_paused, next_due);
            CREATE INDEX IF NOT EXISTS idx_watch_events_wid ON watch_events(watch_id, occurred_at);
            COMMIT;"""
        )
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations VALUES(2, 'watches_v2_indexes', ?)", (now_ts,)
        )
    conn.commit()


def _clean_url(raw):
    if len(raw) > 2000 or re.search(r"[\s\\\x00-\x1f]", raw):
        raise ValueError("Enter a valid HTTP or HTTPS URL.")
    u = urlsplit(raw)
    if u.scheme not in ("http", "https") or not u.hostname or "." not in u.hostname or u.username is not None:
        raise ValueError("Enter a public HTTP or HTTPS URL.")
    host = u.hostname.lower()
    port = u.port
    params = [
        (k, v)
        for k, v in parse_qsl(u.query, keep_blank_values=True)
        if not k.startswith("utm_") and k not in ("igsh", "si", "fbclid")
    ]
    params.sort(key=lambda item: item[0])
    query = urlencode(params)
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((u.scheme.lower(), netloc, u.path.rstrip("/") or "/", query, ""))


def parse_target(raw, platform=None, target_type=None):
    """Normalize URL or handle and infer platform/type when unambiguous."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Send a URL or @handle.")
    if text.startswith(("http://", "https://")):
        url = _clean_url(text)
        u = urlsplit(url)
        host = u.hostname.removeprefix("www.").removeprefix("m.")
        path = u.path
        inferred_platform = None
        inferred_type = None
        if host in ("instagram.com", "instagr.am"):
            inferred_platform = "instagram"
            if re.match(r"^/p/[\w-]+", path):
                inferred_type = "post"
            elif re.match(r"^/(reel|reels|tv)/[\w-]+", path):
                inferred_type = "reel"
            elif re.match(r"^/stories/[\w.]+", path):
                inferred_type = "story"
            elif path not in ("/", "") and not path.startswith("/explore"):
                inferred_type = "profile"
        elif host in ("youtube.com", "youtu.be"):
            inferred_platform = "youtube"
            if host == "youtu.be" or path == "/watch" or path.startswith(("/shorts/", "/live/", "/embed/")):
                inferred_type = "video"
            elif path.startswith(("/@", "/channel/", "/c/", "/user/")):
                inferred_type = "channel"
        elif host in ("reddit.com", "old.reddit.com", "redd.it"):
            inferred_platform = "reddit"
            if "/comments/" in path or host == "redd.it":
                inferred_type = "post"
        elif host in ("facebook.com", "fb.com"):
            inferred_platform = "facebook"
            if "/posts/" in path or "story_fbid=" in u.query or "/permalink" in path:
                inferred_type = "post"
            elif path not in ("/", ""):
                inferred_type = "page"
        elif host == "tiktok.com":
            inferred_platform = "tiktok"
            if "/video/" in path:
                inferred_type = "video"
            elif path.startswith("/@"):
                inferred_type = "profile"
        else:
            inferred_platform = "web"
            inferred_type = "page"

        p = platform or inferred_platform
        tt = target_type or inferred_type
        if not p:
            return {"ambiguous": True, "handle_or_url": url, "is_url": True}
        if not tt:
            allowed = PLATFORMS[p][1]
            if len(allowed) == 1:
                tt = allowed[0]
            else:
                return {"needs_type": True, "platform": p, "handle_or_url": url, "is_url": True}
        canon_netloc = host if u.port is None else f"{host}:{u.port}"
        canon_url = urlunsplit((u.scheme, canon_netloc, u.path, u.query, "")) if p != "web" else url
        key = f"{p}:{tt}:{canon_url}"
        return {
            "ambiguous": False,
            "needs_type": False,
            "platform": p,
            "target_type": tt,
            "handle_or_url": url,
            "canonical_key": key,
            "display_label": url if p == "web" else f"{PLATFORMS[p][0]} {tt}: {u.path.strip('/') or host}",
        }

    # Handle input
    handle = text.lstrip("@").strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{1,64}", handle):
        raise ValueError("Invalid handle or URL.")
    if not platform:
        return {"ambiguous": True, "handle_or_url": "@" + handle, "is_url": False}
    if platform not in PLATFORMS:
        raise ValueError("Unsupported platform.")
    allowed = PLATFORMS[platform][1]
    tt = target_type or (allowed[0] if len(allowed) == 1 else None)
    if not tt:
        return {"needs_type": True, "platform": platform, "handle_or_url": "@" + handle, "is_url": False}
    if tt not in allowed:
        raise ValueError("Unsupported target type for platform.")
    urls = {
        "instagram": f"https://instagram.com/{handle}",
        "youtube": f"https://youtube.com/@{handle}",
        "facebook": f"https://facebook.com/{handle}",
        "tiktok": f"https://tiktok.com/@{handle}",
        "reddit": f"https://reddit.com/u/{handle}",
        "whatsapp_presence": f"wa:{handle}",
    }
    source_url = urls.get(platform, "@" + handle)
    return {
        "ambiguous": False,
        "needs_type": False,
        "platform": platform,
        "target_type": tt,
        "handle_or_url": source_url,
        "canonical_key": f"{platform}:{tt}:{handle}",
        "display_label": f"@{handle}",
    }


def add_watch(conn, parsed, interval_sec, now_ts=None, *, trial_eligible=False):
    now_ts = int(time.time()) if now_ts is None else int(now_ts)
    existing = conn.execute(
        "SELECT id, removed FROM watches WHERE canonical_key=?", (parsed["canonical_key"],)
    ).fetchone()
    if existing and existing[1] == 0:
        return existing[0], False
    if existing and existing[1] == 1:
        wid = existing[0]
        with conn:
            conn.execute(
                """UPDATE watches SET removed=0, paused=0, expiry_paused=0, status='PENDING',
                   latest_result='PENDING', consecutive_kind=NULL, consecutive_count=0,
                   state_since=?, next_due=?, interval_sec=?, failures=0, trial_eligible=?
                   WHERE id=?""",
                (now_ts, now_ts, interval_sec, int(bool(trial_eligible)), wid),
            )
        return wid, True
    with conn:
        cur = conn.execute(
            """INSERT INTO watches(platform, target_type, handle_or_url, canonical_key,
               display_label, mode, status, latest_result, state_since, next_due,
               interval_sec, trial_eligible, created_at)
               VALUES(?,?,?,?,?,'scheduled','PENDING','PENDING',?,?,?,?,?)""",
            (
                parsed["platform"],
                parsed["target_type"],
                parsed["handle_or_url"],
                parsed["canonical_key"],
                parsed["display_label"],
                now_ts,
                now_ts,
                interval_sec,
                int(bool(trial_eligible)),
                now_ts,
            ),
        )
        wid = cur.lastrowid
    return wid, True


def get_watch(conn, wid):
    return conn.execute("SELECT * FROM watches WHERE id=?", (int(wid),)).fetchone()


def list_watches(conn, offset=0, limit=10, include_removed=False):
    clause = "" if include_removed else "WHERE removed=0 "
    return conn.execute(
        f"SELECT * FROM watches {clause}ORDER BY id LIMIT ? OFFSET ?", (limit, offset)
    ).fetchall()


def watch_counts(conn):
    rows = conn.execute(
        "SELECT status, count(*) FROM watches WHERE removed=0 GROUP BY status"
    ).fetchall()
    by_status = {r[0]: r[1] for r in rows}
    events = dict(
        conn.execute(
            "SELECT event_type, count(*) FROM watch_events WHERE event_type IN ('REMOVED','RECOVERED') GROUP BY event_type"
        ).fetchall()
    )
    return {
        "total": sum(by_status.values()),
        "live": by_status.get("ACTIVE", 0),
        "down": by_status.get("UNAVAILABLE", 0),
        "unknown": by_status.get("UNKNOWN", 0) + by_status.get("PENDING", 0) + by_status.get("UNSUPPORTED", 0),
        "removed_events": events.get("REMOVED", 0),
        "recovered_events": events.get("RECOVERED", 0),
    }


def record_check_result(conn, wid, outcome, at_ts, latency_ms=None):
    """Apply provider outcome to watch state machine. Returns confirmed transition event dict or None."""
    row = conn.execute("SELECT * FROM watches WHERE id=?", (wid,)).fetchone()
    if not row or row[20]:  # removed == 1
        return None
    # Unpack by column names using PRAGMA or tuple positions:
    # Let's fetch as dict-like via description so position changes never break.
    cols = [d[0] for d in conn.execute("SELECT * FROM watches LIMIT 0").description]
    w = dict(zip(cols, row))

    state = outcome.state  # ACTIVE, UNAVAILABLE, UNKNOWN, UNSUPPORTED
    prev_confirmed = w["status"]
    interval = max(30, int(w["interval_sec"] or 3600))
    meta = {}
    try:
        meta = json.loads(w["meta_json"] or "{}")
    except ValueError:
        meta = {}
    if outcome.reason:
        meta["last_reason"] = outcome.reason[:240]
    if outcome.evidence:
        meta["last_evidence"] = outcome.evidence[:240]

    # Non-reliable or unsupported observations preserve last confirmed state and break streaks.
    if state in ("UNKNOWN", "UNSUPPORTED"):
        failures = min(w["failures"] + 1, 7)
        backoff = min(86400, max(interval, 60 * (2 ** failures) if interval < 900 else 900 * (2 ** failures)))
        next_due = at_ts + backoff
        with conn:
            conn.execute(
                """UPDATE watches SET latest_result=?, consecutive_kind=NULL, consecutive_count=0,
                   last_attempt=?, next_due=?, failures=?, latency_ms=?, meta_json=? WHERE id=?""",
                (state, at_ts, next_due, failures, latency_ms, json.dumps(meta), wid),
            )
            if prev_confirmed == "PENDING" and state == "UNSUPPORTED":
                conn.execute("UPDATE watches SET status='UNSUPPORTED' WHERE id=?", (wid,))
        return None

    # Baseline observation: establish initial confirmed state with NO change alert.
    if prev_confirmed in ("PENDING", "UNSUPPORTED"):
        with conn:
            conn.execute(
                """UPDATE watches SET status=?, latest_result=?, consecutive_kind=NULL,
                   consecutive_count=0, state_since=?, last_attempt=?, last_success=?,
                   next_due=?, failures=0, latency_ms=?, meta_json=? WHERE id=?""",
                (
                    state,
                    state,
                    at_ts,
                    at_ts,
                    at_ts,
                    at_ts + interval,
                    latency_ms,
                    json.dumps(meta),
                    wid,
                ),
            )
            conn.execute(
                """INSERT INTO watch_events(watch_id, event_type, from_state, to_state,
                   duration_sec, occurred_at, summary, source) VALUES(?,?,?,?,0,?,?,?)""",
                (
                    wid,
                    "BASELINE",
                    prev_confirmed,
                    state,
                    at_ts,
                    f"Baseline {state}: {outcome.reason or 'checked'}",
                    w["handle_or_url"],
                ),
            )
        return None

    # Same as last confirmed state -> reset streak & failures, no transition.
    if state == prev_confirmed:
        with conn:
            conn.execute(
                """UPDATE watches SET latest_result=?, consecutive_kind=NULL, consecutive_count=0,
                   last_attempt=?, last_success=?, next_due=?, failures=0, latency_ms=?, meta_json=?
                   WHERE id=?""",
                (state, at_ts, at_ts, at_ts + interval, latency_ms, json.dumps(meta), wid),
            )
        return None

    # Different from last confirmed state -> require 2 consecutive observations unless definitive.
    needed = 1 if outcome.definitive else 2
    streak = (w["consecutive_count"] + 1) if w["consecutive_kind"] == state else 1
    if streak < needed:
        # Check again on next interval (or prompt retry) to confirm transition.
        with conn:
            conn.execute(
                """UPDATE watches SET latest_result=?, consecutive_kind=?, consecutive_count=?,
                   last_attempt=?, last_success=?, next_due=?, failures=0, latency_ms=?, meta_json=?
                   WHERE id=?""",
                (state, state, streak, at_ts, at_ts, at_ts + interval, latency_ms, json.dumps(meta), wid),
            )
        return None

    # Transition confirmed!
    duration_sec = max(0, at_ts - int(w["state_since"] or at_ts))
    event_type = "REMOVED" if state == "UNAVAILABLE" else "RECOVERED"
    summary = f"{event_type}: {prev_confirmed} → {state} ({outcome.reason or 'confirmed'})"
    with conn:
        conn.execute(
            """UPDATE watches SET status=?, latest_result=?, consecutive_kind=NULL,
               consecutive_count=0, state_since=?, last_attempt=?, last_success=?,
               next_due=?, failures=0, latency_ms=?, meta_json=? WHERE id=?""",
            (state, state, at_ts, at_ts, at_ts, at_ts + interval, latency_ms, json.dumps(meta), wid),
        )
        cur = conn.execute(
            """INSERT INTO watch_events(watch_id, event_type, from_state, to_state,
               duration_sec, occurred_at, summary, source) VALUES(?,?,?,?,?,?,?,?)""",
            (wid, event_type, prev_confirmed, state, duration_sec, at_ts, summary, w["handle_or_url"]),
        )
        event_id = cur.lastrowid
    return {
        "event_id": event_id,
        "watch_id": wid,
        "event_type": event_type,
        "platform": w["platform"],
        "label": w["display_label"],
        "source": w["handle_or_url"],
        "from_state": prev_confirmed,
        "to_state": state,
        "duration_sec": duration_sec,
        "occurred_at": at_ts,
        "reason": outcome.reason,
    }


def toggle_pause_watch(conn, wid, at_ts=None):
    at_ts = int(time.time()) if at_ts is None else int(at_ts)
    row = conn.execute("SELECT paused, removed, handle_or_url, status FROM watches WHERE id=?", (wid,)).fetchone()
    if not row or row[1]:
        raise ValueError("Watch not found.")
    new_paused = 0 if row[0] else 1
    with conn:
        conn.execute("UPDATE watches SET paused=? WHERE id=?", (new_paused, wid))
        conn.execute(
            """INSERT INTO watch_events(watch_id, event_type, from_state, to_state,
               duration_sec, occurred_at, summary, source) VALUES(?,?,?,?,0,?,?,?)""",
            (
                wid,
                "PAUSED" if new_paused else "RESUMED",
                row[3],
                row[3],
                at_ts,
                "Paused by user" if new_paused else "Resumed by user",
                row[2],
            ),
        )
    return bool(new_paused)


def remove_watch(conn, wid, at_ts=None):
    at_ts = int(time.time()) if at_ts is None else int(at_ts)
    row = conn.execute("SELECT removed, status, handle_or_url FROM watches WHERE id=?", (wid,)).fetchone()
    if not row or row[0]:
        return False
    with conn:
        conn.execute("UPDATE watches SET removed=1 WHERE id=?", (wid,))
        conn.execute(
            """INSERT INTO watch_events(watch_id, event_type, from_state, to_state,
               duration_sec, occurred_at, summary, source) VALUES(?,?,?,?,0,?,?,?)""",
            (wid, "REMOVED_WATCH", row[1], "STOPPED", at_ts, "Removed from active watchlist", row[2]),
        )
    return True


def reconcile_expiry(conn, max_watches, unlimited, allowed_platforms, at_ts=None):
    """Pause ineligible watches on expiry and restore expiry-paused watches on renewal without overriding manual pause."""
    at_ts = int(time.time()) if at_ts is None else int(at_ts)
    rows = conn.execute(
        "SELECT id, platform, status, paused, expiry_paused, handle_or_url FROM watches WHERE removed=0 ORDER BY id"
    ).fetchall()
    active_used = 0
    for wid, platform, status, paused, expiry_paused, source in rows:
        platform_ok = allowed_platforms is None or platform in allowed_platforms
        under_limit = unlimited or (max_watches > 0 and active_used < max_watches)
        eligible = platform_ok and under_limit
        if eligible:
            active_used += 1
            if expiry_paused:
                with conn:
                    conn.execute("UPDATE watches SET expiry_paused=0 WHERE id=?", (wid,))
                    conn.execute(
                        """INSERT INTO watch_events(watch_id, event_type, from_state, to_state,
                           duration_sec, occurred_at, summary, source) VALUES(?,?,?,?,0,?,?,?)""",
                        (wid, "RENEWAL_RESUME", status, status, at_ts, "Resumed on renewal", source),
                    )
        else:
            if not expiry_paused:
                with conn:
                    conn.execute("UPDATE watches SET expiry_paused=1 WHERE id=?", (wid,))
                    conn.execute(
                        """INSERT INTO watch_events(watch_id, event_type, from_state, to_state,
                           duration_sec, occurred_at, summary, source) VALUES(?,?,?,?,0,?,?,?)""",
                        (wid, "EXPIRED_PAUSE", status, status, at_ts, "Paused due to expired/ineligible plan", source),
                    )


def resolve_remove_candidates(conn, query):
    """Resolve /remove <ID or handle> explicitly, flagging numeric handle vs ID ambiguity."""
    q = (query or "").strip()
    if not q:
        return {"watches": [], "manuals": [], "ambiguous": False}
    clean = q.lstrip("#@").lower()
    watches = []
    manuals = []
    if clean.isdigit():
        w = conn.execute(
            "SELECT id, display_label, platform FROM watches WHERE id=? AND removed=0", (int(clean),)
        ).fetchone()
        if w:
            watches.append(w)
    # Also search handle matches in watches & manual monitors
    for w in conn.execute(
        "SELECT id, display_label, platform FROM watches WHERE removed=0 AND lower(display_label) IN (?,?)",
        (clean, "@" + clean),
    ).fetchall():
        if w not in watches:
            watches.append(w)
    m = conn.execute("SELECT username, status FROM monitors WHERE username=?", (clean,)).fetchone()
    if m:
        manuals.append(m)
    ambiguous = (len(watches) + len(manuals)) > 1
    return {"watches": watches, "manuals": manuals, "ambiguous": ambiguous}
