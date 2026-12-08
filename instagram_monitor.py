"""Optional official API checks for the single account represented by a local token."""

import asyncio
import os
import re
from datetime import UTC, datetime, timedelta

import httpx


class InstagramMonitor:
    def __init__(
        self,
        store,
        token="",
        enabled=False,
        interval=3600,
        version="v24.0",
        transport=None,
    ):
        if not re.fullmatch(r"v\d{1,2}\.0", version):
            raise ValueError("Invalid Instagram API version")
        if not 900 <= interval <= 86400:
            raise ValueError("Instagram interval must be 900–86400 seconds")
        self.store, self.token, self.enabled = store, token, enabled
        self.interval, self.version, self.transport = interval, version, transport
        self.lock = asyncio.Lock()

    @classmethod
    def from_env(cls, store):
        return cls(
            store,
            os.getenv("INSTAGRAM_ACCESS_TOKEN", "").strip(),
            os.getenv("INSTAGRAM_MONITOR_ENABLED", "false").lower() == "true",
            int(os.getenv("INSTAGRAM_MONITOR_INTERVAL_SECONDS", "3600")),
            os.getenv("INSTAGRAM_API_VERSION", "v24.0"),
        )

    def status(self):
        return self.store.conn.execute(
            "SELECT next_due,failures,last_result,last_checked FROM instagram_check_state WHERE id=1"
        ).fetchone()

    async def check(self):
        if not self.enabled or not self.token:
            return "disabled", None
        async with self.lock:
            current = datetime.now(UTC)
            due, failures, _, _ = self.status()
            if due and datetime.fromisoformat(due) > current:
                # Even on-demand checks must respect the minimum interval/backoff.
                return "waiting", None
            try:
                async with httpx.AsyncClient(
                    timeout=15,
                    follow_redirects=False,
                    trust_env=False,
                    transport=self.transport,
                ) as client:
                    response = await client.get(
                        f"https://graph.instagram.com/{self.version}/me",
                        params={
                            "fields": "id,username,followers_count,follows_count,media_count,biography"
                        },
                        headers={"Authorization": "Bearer " + self.token},
                    )
                if response.status_code != 200:
                    raise ValueError("API unavailable")
                data = response.json()
                if (
                    not isinstance(data, dict)
                    or not str(data.get("id", "")).isdigit()
                    or not re.fullmatch(
                        r"[A-Za-z0-9._]{1,30}", data.get("username", "")
                    )
                ):
                    raise ValueError("Invalid API response")
                for field in ("followers_count", "follows_count", "media_count"):
                    if field in data and (
                        type(data[field]) is not int or data[field] < 0
                    ):
                        raise ValueError("Invalid API count")
                if data.get("biography") is not None and (
                    not isinstance(data["biography"], str)
                    or len(data["biography"]) > 2000
                ):
                    raise ValueError("Invalid biography")
            except (httpx.HTTPError, ValueError, TypeError):
                failures = min(failures + 1, 7)
                delay = min(86400, max(self.interval, 900 * (2**failures)))
                with self.store.conn as c:
                    c.execute(
                        "UPDATE instagram_check_state SET next_due=?,failures=?,last_result='UNKNOWN',last_checked=? WHERE id=1",
                        (
                            (current + timedelta(seconds=delay)).isoformat(),
                            failures,
                            current.isoformat(),
                        ),
                    )
                return "UNKNOWN", None
            previous = self.store.conn.execute(
                "SELECT username,followers,following,posts,biography FROM instagram_snapshots WHERE account_id=? ORDER BY id DESC LIMIT 1",
                (str(data["id"]),),
            ).fetchone()
            snapshot = (
                data["username"],
                data.get("followers_count"),
                data.get("follows_count"),
                data.get("media_count"),
                data.get("biography"),
            )
            with self.store.conn as c:
                c.execute(
                    "INSERT INTO instagram_snapshots(observed,account_id,username,followers,following,posts,biography) VALUES(?,?,?,?,?,?,?)",
                    (current.isoformat(), str(data["id"]), *snapshot),
                )
                c.execute(
                    "UPDATE instagram_check_state SET next_due=?,failures=0,last_result='OK',last_checked=? WHERE id=1",
                    (
                        (current + timedelta(seconds=self.interval)).isoformat(),
                        current.isoformat(),
                    ),
                )
            changes = []
            if previous:
                for label, before, after in zip(
                    ("Username", "Followers", "Following", "Posts", "Bio"),
                    previous,
                    snapshot,
                ):
                    if before is not None and after is not None and before != after:
                        changes.append(
                            f"{label} changed"
                            if label == "Bio"
                            else f"{label}: {before} → {after}"
                        )
            return "OK", (snapshot, changes)

    def summary(self):
        if not self.enabled:
            return "Official API monitoring is disabled. Manual observations remain available."
        if not self.token:
            return "Official API monitoring needs a locally configured Instagram API access token. Never send it in Telegram."
        due, _, result, checked = self.status()
        row = self.store.conn.execute(
            "SELECT observed,username,followers,following,posts FROM instagram_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        lines = [
            "Official API — linked professional account only",
            f"Last check: {result or 'not yet checked'} · {checked or 'never'}",
            f"Next eligible check: {due or 'now'}",
        ]
        if row:
            stamp, name, followers, following, posts = row
            lines.append(
                f"Latest successful snapshot ({stamp}): @{name}\nFollowers: {followers if followers is not None else 'unknown'} · Following: {following if following is not None else 'unknown'} · Posts: {posts if posts is not None else 'unknown'}"
            )
        lines.append(
            "API errors are UNKNOWN, not evidence of a ban or account unavailability."
        )
        return "\n".join(lines)

    async def run(self, bot, admin):
        while True:
            result, payload = await self.check()
            if result == "OK" and payload and payload[1]:
                try:
                    await bot.send_message(
                        chat_id=admin,
                        text="Instagram linked-account change:\n"
                        + "\n".join(payload[1]),
                    )
                except Exception:  # noqa: BLE001 - avoid credential-bearing transport details
                    print("Instagram change notification could not be delivered.")
            await asyncio.sleep(60)
