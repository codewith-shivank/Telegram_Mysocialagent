"""Workspace-scoped watch targets, normalization, and 2-step state machine.

Storage is MongoDB: watch documents live in the shared ``watches`` collection
scoped by ``tenant``. Integer watch IDs (user-facing, per tenant) come from an
atomic ``$inc`` counter. State transitions write the watch document first and
then append the event — crash-safe without multi-document transactions.
"""

import json
import re
import time
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pymongo import ReturnDocument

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


def _next_id(db, tenant, name):
    doc = db["counters"].find_one_and_update(
        {"_id": f"{tenant}:{name}"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return doc["seq"]


def _pub(doc):
    if doc is None:
        return None
    out = dict(doc)
    out.pop("_id", None)
    return out


def migrate_workspace(db, tenant):
    """Idempotent index/singleton setup for one tenant workspace."""
    tenant = str(tenant)
    db["watches"].create_index([("tenant", 1), ("canonical_key", 1)], unique=True)
    db["watches"].create_index([("tenant", 1), ("id", 1)], unique=True)
    db["watches"].create_index(
        [("tenant", 1), ("removed", 1), ("paused", 1), ("expiry_paused", 1), ("next_due", 1)]
    )
    db["watch_events"].create_index([("tenant", 1), ("watch_id", 1), ("_id", -1)])
    db["watch_events"].create_index([("tenant", 1), ("event_type", 1)])
    db["watch_channels"].update_one(
        {"_id": tenant},
        {
            "$setOnInsert": {
                "_id": tenant,
                "tenant": tenant,
                "master_enabled": 1,
                "removed_enabled": 1,
                "recovered_enabled": 1,
                "telegram_enabled": 1,
                "discord_enabled": 0,
                "whatsapp_enabled": 0,
            }
        },
        upsert=True,
    )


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


def _watches(db):
    return db["watches"]


def _events(db):
    return db["watch_events"]


def _insert_event(db, tenant, wid, event_type, from_state, to_state, duration_sec, at_ts, summary, source):
    event_id = _next_id(db, tenant, "watch_events")
    _events(db).insert_one(
        {
            "id": event_id,
            "tenant": str(tenant),
            "watch_id": wid,
            "event_type": event_type,
            "from_state": from_state,
            "to_state": to_state,
            "duration_sec": duration_sec,
            "occurred_at": at_ts,
            "summary": summary,
            "source": source,
        }
    )
    return event_id


def add_watch(db, tenant, parsed, interval_sec, now_ts=None, *, trial_eligible=False):
    tenant = str(tenant)
    now_ts = int(time.time()) if now_ts is None else int(now_ts)
    existing = _watches(db).find_one(
        {"tenant": tenant, "canonical_key": parsed["canonical_key"]},
        {"id": 1, "removed": 1},
    )
    if existing and existing["removed"] == 0:
        return existing["id"], False
    if existing and existing["removed"] == 1:
        wid = existing["id"]
        _watches(db).update_one(
            {"tenant": tenant, "id": wid},
            {
                "$set": {
                    "removed": 0,
                    "paused": 0,
                    "expiry_paused": 0,
                    "status": "PENDING",
                    "latest_result": "PENDING",
                    "consecutive_kind": None,
                    "consecutive_count": 0,
                    "state_since": now_ts,
                    "next_due": now_ts,
                    "interval_sec": interval_sec,
                    "failures": 0,
                    "trial_eligible": int(bool(trial_eligible)),
                }
            },
        )
        return wid, True
    wid = _next_id(db, tenant, "watches")
    _watches(db).insert_one(
        {
            "id": wid,
            "tenant": tenant,
            "platform": parsed["platform"],
            "target_type": parsed["target_type"],
            "handle_or_url": parsed["handle_or_url"],
            "canonical_key": parsed["canonical_key"],
            "display_label": parsed["display_label"],
            "mode": "scheduled",
            "status": "PENDING",
            "latest_result": "PENDING",
            "consecutive_kind": None,
            "consecutive_count": 0,
            "state_since": now_ts,
            "last_attempt": None,
            "last_success": None,
            "next_due": now_ts,
            "interval_sec": interval_sec,
            "failures": 0,
            "latency_ms": None,
            "paused": 0,
            "expiry_paused": 0,
            "removed": 0,
            "trial_eligible": int(bool(trial_eligible)),
            "meta_json": "{}",
            "created_at": now_ts,
        }
    )
    return wid, True


def get_watch(db, tenant, wid):
    doc = _watches(db).find_one({"tenant": str(tenant), "id": int(wid)})
    return _pub(doc)


def list_watches(db, tenant, offset=0, limit=10, include_removed=False):
    query = {"tenant": str(tenant)}
    if not include_removed:
        query["removed"] = 0
    rows = _watches(db).find(query).sort("id", 1).skip(offset).limit(limit)
    return [_pub(d) for d in rows]


def list_due_watches(db, tenant, now_ts, limit=20):
    rows = (
        _watches(db)
        .find(
            {
                "tenant": str(tenant),
                "removed": 0,
                "paused": 0,
                "expiry_paused": 0,
                "next_due": {"$lte": now_ts},
            }
        )
        .sort("next_due", 1)
        .limit(limit)
    )
    return [_pub(d) for d in rows]


def tenants_with_watches(db):
    return db["watches"].distinct("tenant")


def latest_watch_activity(db, tenant):
    doc = _watches(db).find_one(
        {"tenant": str(tenant), "removed": 0},
        {"interval_sec": 1, "latency_ms": 1, "last_attempt": 1},
        sort=[("last_attempt", -1)],
    )
    if not doc:
        return None
    return (doc.get("interval_sec"), doc.get("latency_ms"), doc.get("last_attempt"))


def list_watch_events(db, tenant, wid, limit=5):
    rows = (
        _events(db)
        .find({"tenant": str(tenant), "watch_id": int(wid)})
        .sort("_id", -1)
        .limit(limit)
    )
    return [_pub(d) for d in rows]


def get_watch_by_key(db, tenant, canonical_key):
    """Active watch for a canonical key, or None (duplicate detection on add)."""
    doc = _watches(db).find_one(
        {"tenant": str(tenant), "canonical_key": canonical_key, "removed": 0},
        {"id": 1},
    )
    return _pub(doc)


def recent_watch_alerts(db, tenant, limit=6):
    """Recent REMOVED/RECOVERED/BASELINE events as (label, event_type, occurred_at)."""
    rows = (
        _events(db)
        .find(
            {
                "tenant": str(tenant),
                "event_type": {"$in": ["REMOVED", "RECOVERED", "BASELINE"]},
            },
            {"event_type": 1, "occurred_at": 1, "watch_id": 1},
        )
        .sort("_id", -1)
        .limit(limit)
    )
    labels = {
        d["id"]: d.get("display_label")
        for d in _watches(db).find(
            {"tenant": str(tenant)}, {"id": 1, "display_label": 1}
        )
    }
    return [
        (labels.get(d["watch_id"]), d["event_type"], d["occurred_at"]) for d in rows
    ]


def watch_counts(db, tenant):
    tenant = str(tenant)
    by_status = {}
    for doc in _watches(db).aggregate(
        [
            {"$match": {"tenant": tenant, "removed": 0}},
            {"$group": {"_id": "$status", "n": {"$sum": 1}}},
        ]
    ):
        by_status[doc["_id"]] = doc["n"]
    events = {}
    for doc in _events(db).aggregate(
        [
            {
                "$match": {
                    "tenant": tenant,
                    "event_type": {"$in": ["REMOVED", "RECOVERED"]},
                }
            },
            {"$group": {"_id": "$event_type", "n": {"$sum": 1}}},
        ]
    ):
        events[doc["_id"]] = doc["n"]
    return {
        "total": sum(by_status.values()),
        "live": by_status.get("ACTIVE", 0),
        "down": by_status.get("UNAVAILABLE", 0),
        "unknown": by_status.get("UNKNOWN", 0) + by_status.get("PENDING", 0) + by_status.get("UNSUPPORTED", 0),
        "removed_events": events.get("REMOVED", 0),
        "recovered_events": events.get("RECOVERED", 0),
    }


def record_check_result(db, tenant, wid, outcome, at_ts, latency_ms=None):
    """Apply provider outcome to watch state machine. Returns confirmed transition event dict or None."""
    tenant = str(tenant)
    w = get_watch(db, tenant, wid)
    if not w:
        return None
    if w["removed"]:
        return None

    state = outcome.state  # ACTIVE, UNAVAILABLE, UNKNOWN, UNSUPPORTED
    prev_confirmed = w["status"]
    interval = max(30, int(w["interval_sec"] or 3600))
    meta = {}
    try:
        meta = json.loads(w.get("meta_json") or "{}")
    except ValueError:
        meta = {}
    if outcome.reason:
        meta["last_reason"] = outcome.reason[:240]
    if outcome.evidence:
        meta["last_evidence"] = outcome.evidence[:240]
    meta_json = json.dumps(meta)
    coll = _watches(db)
    match = {"tenant": tenant, "id": int(wid)}

    # Non-reliable or unsupported observations preserve last confirmed state and break streaks.
    if state in ("UNKNOWN", "UNSUPPORTED"):
        failures = min(w["failures"] + 1, 7)
        backoff = min(86400, max(interval, 60 * (2 ** failures) if interval < 900 else 900 * (2 ** failures)))
        next_due = at_ts + backoff
        update = {
            "latest_result": state,
            "consecutive_kind": None,
            "consecutive_count": 0,
            "last_attempt": at_ts,
            "next_due": next_due,
            "failures": failures,
            "latency_ms": latency_ms,
            "meta_json": meta_json,
        }
        if prev_confirmed == "PENDING" and state == "UNSUPPORTED":
            update["status"] = "UNSUPPORTED"
        coll.update_one(match, {"$set": update})
        return None

    # Baseline observation: establish initial confirmed state with NO change alert.
    if prev_confirmed in ("PENDING", "UNSUPPORTED"):
        coll.update_one(
            match,
            {
                "$set": {
                    "status": state,
                    "latest_result": state,
                    "consecutive_kind": None,
                    "consecutive_count": 0,
                    "state_since": at_ts,
                    "last_attempt": at_ts,
                    "last_success": at_ts,
                    "next_due": at_ts + interval,
                    "failures": 0,
                    "latency_ms": latency_ms,
                    "meta_json": meta_json,
                }
            },
        )
        _insert_event(
            db, tenant, wid, "BASELINE", prev_confirmed, state, 0, at_ts,
            f"Baseline {state}: {outcome.reason or 'checked'}", w["handle_or_url"],
        )
        return None

    # Same as last confirmed state -> reset streak & failures, no transition.
    if state == prev_confirmed:
        coll.update_one(
            match,
            {
                "$set": {
                    "latest_result": state,
                    "consecutive_kind": None,
                    "consecutive_count": 0,
                    "last_attempt": at_ts,
                    "last_success": at_ts,
                    "next_due": at_ts + interval,
                    "failures": 0,
                    "latency_ms": latency_ms,
                    "meta_json": meta_json,
                }
            },
        )
        return None

    # Different from last confirmed state -> require 2 consecutive observations unless definitive.
    needed = 1 if outcome.definitive else 2
    streak = (w["consecutive_count"] + 1) if w["consecutive_kind"] == state else 1
    if streak < needed:
        # Check again on next interval (or prompt retry) to confirm transition.
        coll.update_one(
            match,
            {
                "$set": {
                    "latest_result": state,
                    "consecutive_kind": state,
                    "consecutive_count": streak,
                    "last_attempt": at_ts,
                    "last_success": at_ts,
                    "next_due": at_ts + interval,
                    "failures": 0,
                    "latency_ms": latency_ms,
                    "meta_json": meta_json,
                }
            },
        )
        return None

    # Transition confirmed!
    duration_sec = max(0, at_ts - int(w["state_since"] or at_ts))
    event_type = "REMOVED" if state == "UNAVAILABLE" else "RECOVERED"
    summary = f"{event_type}: {prev_confirmed} → {state} ({outcome.reason or 'confirmed'})"
    coll.update_one(
        match,
        {
            "$set": {
                "status": state,
                "latest_result": state,
                "consecutive_kind": None,
                "consecutive_count": 0,
                "state_since": at_ts,
                "last_attempt": at_ts,
                "last_success": at_ts,
                "next_due": at_ts + interval,
                "failures": 0,
                "latency_ms": latency_ms,
                "meta_json": meta_json,
            }
        },
    )
    event_id = _insert_event(
        db, tenant, wid, event_type, prev_confirmed, state, duration_sec, at_ts,
        summary, w["handle_or_url"],
    )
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


def toggle_pause_watch(db, tenant, wid, at_ts=None):
    at_ts = int(time.time()) if at_ts is None else int(at_ts)
    tenant = str(tenant)
    w = get_watch(db, tenant, wid)
    if not w or w["removed"]:
        raise ValueError("Watch not found.")
    new_paused = 0 if w["paused"] else 1
    _watches(db).update_one(
        {"tenant": tenant, "id": int(wid)}, {"$set": {"paused": new_paused}}
    )
    _insert_event(
        db, tenant, wid,
        "PAUSED" if new_paused else "RESUMED",
        w["status"], w["status"], 0, at_ts,
        "Paused by user" if new_paused else "Resumed by user",
        w["handle_or_url"],
    )
    return bool(new_paused)


def remove_watch(db, tenant, wid, at_ts=None):
    at_ts = int(time.time()) if at_ts is None else int(at_ts)
    tenant = str(tenant)
    w = get_watch(db, tenant, wid)
    if not w or w["removed"]:
        return False
    _watches(db).update_one(
        {"tenant": tenant, "id": int(wid)}, {"$set": {"removed": 1}}
    )
    _insert_event(
        db, tenant, wid, "REMOVED_WATCH", w["status"], "STOPPED", 0, at_ts,
        "Removed from active watchlist", w["handle_or_url"],
    )
    return True


def reconcile_expiry(db, tenant, max_watches, unlimited, allowed_platforms, at_ts=None):
    """Pause ineligible watches on expiry and restore expiry-paused watches on renewal without overriding manual pause."""
    at_ts = int(time.time()) if at_ts is None else int(at_ts)
    tenant = str(tenant)
    rows = list(
        _watches(db)
        .find(
            {"tenant": tenant, "removed": 0},
            {"id": 1, "platform": 1, "status": 1, "paused": 1, "expiry_paused": 1, "handle_or_url": 1},
        )
        .sort("id", 1)
    )
    active_used = 0
    for row in rows:
        wid = row["id"]
        platform_ok = allowed_platforms is None or row["platform"] in allowed_platforms
        under_limit = unlimited or (max_watches > 0 and active_used < max_watches)
        eligible = platform_ok and under_limit
        if eligible:
            active_used += 1
            if row["expiry_paused"]:
                _watches(db).update_one(
                    {"tenant": tenant, "id": wid}, {"$set": {"expiry_paused": 0}}
                )
                _insert_event(
                    db, tenant, wid, "RENEWAL_RESUME", row["status"], row["status"], 0, at_ts,
                    "Resumed on renewal", row["handle_or_url"],
                )
        else:
            if not row["expiry_paused"]:
                _watches(db).update_one(
                    {"tenant": tenant, "id": wid}, {"$set": {"expiry_paused": 1}}
                )
                _insert_event(
                    db, tenant, wid, "EXPIRED_PAUSE", row["status"], row["status"], 0, at_ts,
                    "Paused due to expired/ineligible plan", row["handle_or_url"],
                )


def resolve_remove_candidates(db, tenant, query):
    """Resolve /remove <ID or handle> explicitly, flagging numeric handle vs ID ambiguity."""
    tenant = str(tenant)
    q = (query or "").strip()
    if not q:
        return {"watches": [], "manuals": [], "ambiguous": False}
    clean = q.lstrip("#@").lower()
    watches = []
    manuals = []
    if clean.isdigit():
        w = get_watch(db, tenant, int(clean))
        if w and w["removed"] == 0:
            watches.append(w)
    for doc in _watches(db).find(
        {
            "tenant": tenant,
            "removed": 0,
            "display_label": {"$in": [clean, "@" + clean]},
        },
        {"id": 1, "display_label": 1, "platform": 1},
    ):
        entry = _pub(doc)
        if entry not in watches:
            watches.append(entry)
    manual = db["monitors"].find_one(
        {"tenant": tenant, "username": clean}, {"username": 1, "status": 1}
    )
    if manual:
        manuals.append({"username": manual["username"], "status": manual["status"]})
    ambiguous = (len(watches) + len(manuals)) > 1
    return {"watches": watches, "manuals": manuals, "ambiguous": ambiguous}
