"""Read-only integrity verification against MongoDB; never prints file contents."""

import hashlib
import os
from pathlib import Path

from dotenv import load_dotenv
from pymongo.errors import PyMongoError

from mongo_db import MongoUnavailable, get_database


def _evidence_roots(owner_root):
    roots = [owner_root]
    parent = owner_root.parent
    roots.extend(sorted(parent.glob("users/*/evidence")))
    roots.extend(sorted(parent.glob("tenants/*/evidence")))
    return [r.resolve() for r in roots if r.is_dir()]


def main():
    load_dotenv(os.getenv("BOT_ENV_FILE", ".env.telegram"), encoding="utf-8-sig")
    root = Path(os.getenv("EVIDENCE_DIRECTORY", "private-data/evidence")).resolve()
    roots = _evidence_roots(root)
    db = get_database()
    failed = 0
    count = 0
    for collection in ("evidence", "meta_evidence"):
        if collection not in db.list_collection_names():
            continue
        for doc in db[collection].find({}, {"cid": 1, "path": 1, "bytes": 1, "sha256": 1}):
            count += 1
            cid, name, size, digest = doc["cid"], doc["path"], doc["bytes"], doc["sha256"]
            good = False
            for base in roots:
                path = (base / cid / name).resolve()
                if not path.is_relative_to(base) or not path.is_file():
                    continue
                data = path.read_bytes()
                if len(data) == size and hashlib.sha256(data).hexdigest() == digest:
                    good = True
                    break
            failed += not good
            print(f"Case {cid}: {'PASS' if good else 'FAIL'} SHA-256 {digest}")
    print(f"MongoDB verification: attachments checked: {count}; failures: {failed}")
    return int(bool(failed))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, PyMongoError, ValueError, MongoUnavailable):
        raise SystemExit(
            "Verification failed; check MONGODB_URI and evidence folders."
        ) from None
