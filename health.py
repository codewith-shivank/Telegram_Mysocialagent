"""Read-only worker heartbeat. No credentials or user information in output."""

import os
import sqlite3
import time
from pathlib import Path

from dotenv import load_dotenv


def healthy():
    load_dotenv(os.getenv("BOT_ENV_FILE", ".env.telegram"), encoding="utf-8-sig")
    db = (
        Path(os.getenv("TELEGRAM_DATABASE_PATH", "private-data/telegram.db"))
        .resolve()
        .with_name("members.db")
    )
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    try:
        return (
            conn.execute(
                "SELECT count(*) FROM health WHERE name IN ('dispatcher','scheduler') AND at>?",
                (time.time() - 240,),
            ).fetchone()[0]
            == 2
        )
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        raise SystemExit(0 if healthy() else 1)
    except sqlite3.Error:
        raise SystemExit(1) from None
