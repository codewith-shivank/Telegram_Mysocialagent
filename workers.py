"""Async single-poller jobs, shared owner/member alert routing, and watch workers."""

import asyncio
import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

import httpx

from evidence_store import Store
from i18n import t
from instagram_monitor import InstagramMonitor
from member_panels import _wa_dest, wa_ready
from membership import DAY, enabled, now
from providers import run_provider_check
from watches import (
    duration_str,
    reconcile_expiry,
    record_check_result,
    utc_str,
)


def linked(l, uid, store):
    user = l.member(uid)
    plan = l.access(uid)
    account = os.getenv(f"IG_ACCOUNT_{uid}", "")
    token = os.getenv(f"IG_TOKEN_{uid}", "")
    if not (plan["minutes"] and token and account and not user["blocked"]):
        return InstagramMonitor(store)
    return InstagramMonitor(
        store,
        token,
        True,
        60 * max(plan["minutes"], user["minutes"]),
        os.getenv("INSTAGRAM_API_VERSION", "v24.0"),
        facebook_ig_id=account,
    )


def _discord_dest(uid, user):
    return (user["discord_target"] or os.getenv(f"DISCORD_WEBHOOK_{uid}", "")).strip()


def discord_eligible(l, uid, is_owner=False):
    if is_owner:
        return True
    plan = l.access(uid)
    return plan["tier"] in ("Pro", "Premium")


def format_watch_alert(lang, event):
    key = "alert_removed" if event["event_type"] == "REMOVED" else "alert_recovered"
    return t(
        lang,
        key,
        label=event["label"],
        platform=event["platform"].title(),
        prev=event["from_state"],
        duration=duration_str(event["duration_sec"]),
        at_utc=utc_str(event["occurred_at"]),
        source=event["source"],
    )


def enqueue_watch_alerts(l, uid, event, *, is_owner=False):
    """Shared owner and member alert routing respecting master, event-type, and channel switches."""
    user = l.member(uid)
    if user["blocked"] or not user["alerts_master"]:
        return
    if event["event_type"] == "REMOVED" and not user["alert_removed"]:
        return
    if event["event_type"] == "RECOVERED" and not user["alert_recovered"]:
        return
    body = format_watch_alert(user["lang"], event)
    ekey = f"watch:{uid}:{event['event_id']}"
    if not user["mute"]:
        tag = f"tg:{ekey}"
        l.enqueue(uid, body, "owner_alert" if is_owner else "alert", tag=tag)
        l.record_delivery(ekey, uid, "telegram", str(uid), "queued")
    if user["discord_enabled"] and discord_eligible(l, uid, is_owner) and _discord_dest(uid, user):
        tag = f"dc:{ekey}"
        l.enqueue(uid, body, "discord", tag=tag)
        l.record_delivery(ekey, uid, "discord", _discord_dest(uid, user), "queued")
    wa_cfg = bool(
        os.getenv("WHATSAPP_TOKEN")
        and os.getenv("WHATSAPP_TEMPLATE")
        and os.getenv("WHATSAPP_PHONE_ID")
    )
    wa_ok = bool(
        user["wa"]
        and (wa_ready(uid) or (wa_cfg and user["wa_verified"] and user["wa_number"]))
        and (is_owner or l.access(uid)["whatsapp"])
    )
    if wa_ok:
        tag = f"wa:{ekey}"
        dest = user["wa_number"] or os.getenv(f"WHATSAPP_TO_{uid}", "")
        l.enqueue(uid, body, "wa", tag=tag)
        l.record_delivery(ekey, uid, "wa", dest, "queued")


def enqueue_owner_instagram_alert(l, owner, changes):
    """Route owner Instagram linked-account changes through shared delivery logic."""
    user = l.member(owner)
    if user["blocked"] or not user["alerts_master"] or user["mute"]:
        return
    body = "Instagram linked-account change:\n" + "\n".join(changes)
    l.enqueue(owner, body, "owner_alert")
    if user["discord_enabled"] and _discord_dest(owner, user):
        l.enqueue(owner, body, "discord")
    if user["wa"] and wa_ready(owner):
        l.enqueue(owner, body, "wa")


async def scan_workspace_watches(
    l,
    uid,
    store,
    *,
    is_owner=False,
    simulator=None,
    now_fn=now,
    semaphore=None,
):
    """Reconcile expiry and run due scheduled watches for one workspace."""
    current_ts = int(now_fn())
    if is_owner:
        reconcile_expiry(store.conn, 0, True, None, current_ts)
    else:
        q = l.auto_quota(uid)
        reconcile_expiry(store.conn, q["max_watches"], q["unlimited"], q["allowed_platforms"], current_ts)

    due_rows = store.conn.execute(
        """SELECT * FROM watches
           WHERE removed=0 AND paused=0 AND expiry_paused=0 AND next_due<=?
           ORDER BY next_due LIMIT 20""",
        (current_ts,),
    ).fetchall()
    if not due_rows:
        return []
    cols = [d[0] for d in store.conn.execute("SELECT * FROM watches LIMIT 0").description]
    transitions = []
    sem = semaphore or asyncio.Semaphore(4)

    async def check_one(raw):
        w = dict(zip(cols, raw))
        async with sem:
            outcome, latency_ms = await run_provider_check(w, simulator=simulator)
        return w, outcome, latency_ms

    results = await asyncio.gather(*(check_one(row) for row in due_rows))
    for w, outcome, latency_ms in results:
        l.sql("UPDATE members SET checks=checks+1 WHERE uid=?", (uid,))
        event = record_check_result(store.conn, w["id"], outcome, current_ts, latency_ms=latency_ms)
        if event:
            transitions.append(event)
            enqueue_watch_alerts(l, uid, event, is_owner=is_owner)
    return transitions


def _scheduler_heartbeat(l):
    """Refresh scheduler liveness; a heartbeat failure must never abort a scan."""
    try:
        l.sql("INSERT OR REPLACE INTO health VALUES('scheduler',?)", (now(),))
    except Exception:  # noqa: BLE001 - freshness is retried next workspace/cycle
        pass


def _event_best_effort(l, category, uid=None):
    """Record an event without letting a ledger failure abort the caller."""
    try:
        l.event(category, uid)
    except Exception:  # noqa: BLE001 - isolation beats bookkeeping here
        pass


async def scan(l, owner, *, simulator=None, now_fn=now, owner_db=None, owner_evidence=None):
    sem = asyncio.Semaphore(4)
    _scheduler_heartbeat(l)
    if owner_db and owner_evidence:
        # Isolate the owner workspace exactly like members below: one broken
        # or locked workspace must never abort the remaining scans, the
        # scheduler heartbeat, or the daily backup that follows this scan.
        owner_store = None
        try:
            owner_store = Store(owner_db, owner_evidence)
            await scan_workspace_watches(
                l, owner, owner_store, is_owner=True, simulator=simulator, now_fn=now_fn, semaphore=sem
            )
        except (ValueError, sqlite3.Error, OSError):
            _event_best_effort(l, "scan_failed", owner)
        finally:
            if owner_store is not None:
                owner_store.conn.close()
        _scheduler_heartbeat(l)

    seen_uids = set()
    for key in tuple(os.environ):
        if not re.fullmatch(r"IG_ACCOUNT_[1-9]\d{0,15}", key):
            continue
        uid = int(key.split("_")[-1])
        if uid == owner:
            continue
        member = l.sql("SELECT blocked FROM members WHERE uid=?", (uid,)).fetchone()
        if not member or member["blocked"]:
            continue
        if not enabled("PUBLIC_LAUNCH_APPROVED") and str(uid) not in os.getenv(
            "TESTER_IDS", ""
        ).split(","):
            continue
        seen_uids.add(uid)
        root = l.folder / "users" / str(uid)
        store = None
        try:
            store = Store(root / "telegram.db", root / "evidence")
            api = linked(l, uid, store)
            result, payload = await api.check()
            if result in ("OK", "UNKNOWN"):
                l.sql("UPDATE members SET checks=checks+1 WHERE uid=?", (uid,))
            if result == "UNKNOWN":
                l.event("instagram_unavailable", uid)
            if payload and payload[1] and not l.member(uid)["mute"]:
                body = "Linked Instagram changes\n" + "\n".join(payload[1])
                l.enqueue(uid, body, "alert")
                if l.member(uid)["wa"] and l.access(uid)["whatsapp"] and wa_ready(uid):
                    l.enqueue(uid, body, "wa")
            await scan_workspace_watches(
                l, uid, store, is_owner=False, simulator=simulator, now_fn=now_fn, semaphore=sem
            )
        except (ValueError, sqlite3.Error, OSError):
            _event_best_effort(l, "scan_failed", uid)
        finally:
            if store is not None:
                store.conn.close()
        _scheduler_heartbeat(l)
        await asyncio.sleep(0)

    # Also scan member workspaces that have scheduled watches without linked IG env vars.
    for (uid,) in l.sql("SELECT uid FROM members WHERE uid<>? AND blocked=0", (owner,)).fetchall():
        if uid in seen_uids:
            continue
        if not enabled("PUBLIC_LAUNCH_APPROVED") and str(uid) not in os.getenv(
            "TESTER_IDS", ""
        ).split(","):
            continue
        root = l.folder / "users" / str(uid)
        db_file = root / "telegram.db"
        if not db_file.is_file():
            continue
        store = None
        try:
            store = Store(db_file, root / "evidence")
            await scan_workspace_watches(
                l, uid, store, is_owner=False, simulator=simulator, now_fn=now_fn, semaphore=sem
            )
        except (ValueError, sqlite3.Error, OSError):
            _event_best_effort(l, "scan_failed", uid)
        finally:
            if store is not None:
                store.conn.close()
        _scheduler_heartbeat(l)


async def whatsapp(uid, body, *, to_number=None):
    version = os.getenv("INSTAGRAM_API_VERSION", "v24.0")
    if not re.fullmatch(r"v\d{1,2}\.0", version):
        raise ValueError("API version")
    dest = to_number or os.environ[f"WHATSAPP_TO_{uid}"]
    async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
        response = await client.post(
            f"https://graph.facebook.com/{version}/{os.environ['WHATSAPP_PHONE_ID']}/messages",
            headers={"Authorization": "Bearer " + os.environ["WHATSAPP_TOKEN"]},
            json={
                "messaging_product": "whatsapp",
                "to": dest,
                "type": "template",
                "template": {
                    "name": os.environ["WHATSAPP_TEMPLATE"],
                    "language": {"code": os.getenv("WHATSAPP_LANGUAGE", "en_US")},
                    "components": [
                        {
                            "type": "body",
                            "parameters": [{"type": "text", "text": " ".join(body.split())}],
                        }
                    ],
                },
            },
        )
        response.raise_for_status()
        data = response.json()
        messages = data.get("messages")
        if not messages:
            raise ValueError("Template not accepted")
        return messages[0].get("id", "")


async def discord_send(dest, body):
    if not re.fullmatch(r"https://(discord\.com|discordapp\.com)/api/webhooks/\d+/[\w-]+", dest):
        raise ValueError("Invalid Discord webhook URL")
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        response = await client.post(dest, json={"content": body[:1900]})
        response.raise_for_status()


async def deliver(l, bot, owner, *, discord_sink=None, wa_sink=None):
    row = l.sql(
        "SELECT * FROM queue WHERE done=0 AND due<=? ORDER BY priority DESC,id LIMIT 1", (now(),)
    ).fetchone()
    if not row:
        return
    uid, kind = row["uid"], row["kind"]
    user = l.member(uid)
    is_owner = uid == owner
    tag = row["tag"] or f"q:{row['id']}"
    ekey = tag.split(":", 1)[1] if ":" in tag and tag.startswith(("tg:", "dc:", "wa:")) else tag
    dest = _wa_dest(uid, user) if kind == "wa" else _discord_dest(uid, user) if kind == "discord" else str(uid)
    done = 1
    try:
        if (
            (user["blocked"] and kind != "support")
            or (kind == "owner_alert" and (user["mute"] or not user["alerts_master"]))
            or (kind == "news" and not user["news"])
            or (kind == "alert" and (user["mute"] or not user["alerts_master"]))
            or (
                kind == "wa"
                and (
                    not user["alerts_master"]
                    or not user["wa"]
                    or not (is_owner or l.access(uid)["whatsapp"])
                    or not (wa_ready(uid) or user["wa_number"])
                )
            )
            or (
                kind == "discord"
                and (
                    not user["alerts_master"]
                    or not user["discord_enabled"]
                    or not discord_eligible(l, uid, is_owner)
                    or not _discord_dest(uid, user)
                )
            )
        ):
            done = 2
        elif (
            uid != owner
            and not enabled("PUBLIC_LAUNCH_APPROVED")
            and str(uid) not in os.getenv("TESTER_IDS", "").split(",")
        ):
            done = 2
        elif kind == "wa":
            if wa_sink is not None:
                ref = await wa_sink(uid, row["body"], dest)
            else:
                ref = await whatsapp(uid, row["body"], to_number=dest)
            l.record_delivery(ekey, uid, "wa", dest, "accepted", provider_ref=str(ref or ""))
        elif kind == "discord":
            if discord_sink is not None:
                await discord_sink(dest, row["body"])
            else:
                await discord_send(dest, row["body"])
            l.record_delivery(ekey, uid, "discord", dest, "accepted")
        else:
            await bot.send_message(chat_id=uid, text=row["body"], disable_web_page_preview=True)
            if kind in ("alert", "owner_alert"):
                l.record_delivery(ekey, uid, "telegram", str(uid), "delivered")
    except (httpx.TimeoutException, asyncio.TimeoutError):
        # Ambiguous timeout: do not blindly resend external alerts; mark for review.
        done = -1
        if kind in ("wa", "discord", "alert", "owner_alert"):
            l.record_delivery(ekey, uid, kind, dest, "timeout_review", error_code="timeout")
        l.event("delivery_timeout_review", uid)
    except Exception as exc:
        done = -1 if row["attempts"] >= 5 else 0
        if kind in ("wa", "discord", "alert", "owner_alert"):
            l.record_delivery(
                ekey, uid, kind, dest, "failed", error_code=type(exc).__name__[:40]
            )
        l.event("delivery_abandoned" if done else "delivery_retry", uid)
    l.sql(
        "UPDATE queue SET done=?,due=?,attempts=attempts+1 WHERE id=?",
        (done, now() + 30 * 2 ** row["attempts"], row["id"]),
    )


def backup(folder, evidence, db):
    folder = Path(folder).resolve()
    db = Path(db).resolve()
    evidence = Path(evidence).resolve()
    root = folder / "backups"
    root.mkdir(exist_ok=True)
    stamp = now() // DAY
    target = root / f"daily-{stamp}"
    if target.exists():
        return
    with tempfile.TemporaryDirectory(dir=root) as temp:
        stage = Path(temp) / "snapshot"
        stage.mkdir()
        jobs = [
            (Path("owner/telegram.db"), db, evidence),
            (Path("members.db"), folder / "members.db", None),
        ]
        for user_db in folder.glob("users/*/telegram.db"):
            jobs.append(
                (Path("users") / user_db.parent.name / "telegram.db", user_db, user_db.parent / "evidence")
            )
        for rel, source, files in jobs:
            dest = stage / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
            out = sqlite3.connect(dest)
            try:
                src.backup(out)
                if out.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Backup corrupt")
            finally:
                src.close()
                out.close()
            if files is None or not files.is_dir():
                continue
            if root.is_relative_to(files.resolve()):
                raise ValueError("Unsafe backup path")
            for file in files.glob("*/*"):
                if file.is_file() and file.resolve().is_relative_to(files.resolve()):
                    copy = dest.parent / "evidence" / file.relative_to(files)
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(file, copy)
        stage.rename(target)
    for old in root.glob("daily-*"):
        if (
            re.fullmatch(r"daily-\d+", old.name)
            and old.resolve().parent == root
            and int(old.name[6:]) <= stamp - 7
        ):
            shutil.rmtree(old)


async def run_jobs(l, bot, owner, db, evidence, billing=None, *, simulator=None):
    async def payments():
        while True:
            try:
                billing.crypto_expire()
                await billing.follow_up()
            except Exception:
                _event_best_effort(l, "billing_worker_error")
            await asyncio.sleep(60)

    async def routine():
        while True:
            # Sections are isolated: a scan (or purge/backup) failure must not
            # skip the others, and heartbeats measure loop liveness even when
            # one workspace keeps failing its scans.
            try:
                l.reminders()
                l.sql("DELETE FROM events WHERE at<?", (now() - 30 * DAY,))
                # Preserve done=-1 (ambiguous timeout / exhausted retries) for owner review.
                l.sql("DELETE FROM queue WHERE done IN (1,2) AND due<?", (now() - 7 * DAY,))
            except Exception:
                _event_best_effort(l, "scheduler_error")
            _scheduler_heartbeat(l)
            try:
                await scan(l, owner, simulator=simulator, owner_db=db, owner_evidence=evidence)
            except Exception:
                _event_best_effort(l, "scheduler_error")
            _scheduler_heartbeat(l)
            try:
                await asyncio.to_thread(backup, l.folder, evidence, db)
                l.sql("INSERT OR REPLACE INTO health VALUES('backup',?)", (now(),))
            except Exception:
                _event_best_effort(l, "backup_error")
            await asyncio.sleep(60)

    async def dispatch():
        clock = asyncio.get_running_loop().time
        last_heartbeat = 0.0
        while True:
            try:
                await deliver(l, bot, owner)
            except Exception:
                _event_best_effort(l, "queue_error")
            # Heartbeat measures loop liveness, independent of delivery success.
            try:
                if clock() - last_heartbeat >= 15 or not l.sql(
                    "SELECT 1 FROM health WHERE name='dispatcher'"
                ).fetchone():
                    l.sql("INSERT OR REPLACE INTO health VALUES('dispatcher',?)", (now(),))
                    last_heartbeat = clock()
            except Exception:  # noqa: BLE001 - retried on the next iteration
                pass
            await asyncio.sleep(1)

    jobs = [routine(), dispatch()]
    if billing and (billing.razor or billing.crypto):
        jobs.append(payments())
    await asyncio.gather(*jobs)
