"""Read-only worker heartbeat check against MongoDB. No credentials in output."""

import os
import time

from dotenv import load_dotenv

from mongo_db import get_database


def healthy():
    load_dotenv(os.getenv("BOT_ENV_FILE", ".env.telegram"), encoding="utf-8-sig")
    db = get_database()
    return (
        db["health"].count_documents(
            {
                "_id": {"$in": ["dispatcher", "scheduler"]},
                "at": {"$gt": time.time() - 240},
            }
        )
        == 2
    )


if __name__ == "__main__":
    try:
        raise SystemExit(0 if healthy() else 1)
    except Exception:
        raise SystemExit(1) from None
