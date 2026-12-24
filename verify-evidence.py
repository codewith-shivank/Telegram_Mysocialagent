"""Read-only integrity verification; never prints file contents or credentials."""

import hashlib
import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv


def main():
    load_dotenv(os.getenv("BOT_ENV_FILE", ".env.telegram"), encoding="utf-8-sig")
    db = Path(os.getenv("TELEGRAM_DATABASE_PATH", "private-data/telegram.db")).resolve()
    root = Path(os.getenv("EVIDENCE_DIRECTORY", "private-data/evidence")).resolve()
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    failed = 0
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Database integrity failure")
        count = 0
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        queries = ["SELECT cid,path,bytes,sha256 FROM evidence"]
        if "meta_evidence" in tables:
            queries.append("SELECT cid,path,bytes,sha256 FROM meta_evidence")
        for cid, name, size, digest in conn.execute(" UNION ALL ".join(queries)):
            count += 1
            path = (root / cid / name).resolve()
            good = path.is_relative_to(root) and path.is_file()
            if good:
                data = path.read_bytes()
                good = len(data) == size and hashlib.sha256(data).hexdigest() == digest
            failed += not good
            print(f"Case {cid}: {'PASS' if good else 'FAIL'} SHA-256 {digest}")
        print(
            f"SQLite integrity: PASS; attachments checked: {count}; failures: {failed}"
        )
    finally:
        conn.close()
    return int(bool(failed))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, sqlite3.Error, ValueError):
        raise SystemExit(
            "Verification failed; check local paths and database."
        ) from None
