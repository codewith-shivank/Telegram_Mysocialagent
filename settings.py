"""Read credentials only from process variables or local, untracked configuration."""

import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv


def load_settings():
    load_dotenv(os.getenv("BOT_ENV_FILE", ".env.telegram"), encoding="utf-8-sig")
    if os.getenv("PAYMENTS_MODE") == "test":
        path = Path(os.getenv("RAZORPAY_TEST_ENV", "RazorKeys/razorpay-keys.env"))
        if path.is_file():
            source = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
            if not (source.get("RAZORPAY_KEY_ID") or "").startswith("rzp_test_"):
                raise ValueError("A test key pair is required.")
            for key in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
                if source.get(key) and not os.getenv(key):
                    os.environ[key] = source[key]
        candidates = list(path.parent.glob("*.test"))
        if len(candidates) == 1 and not os.getenv("RAZORPAY_WEBHOOK_SECRET"):
            extra = dotenv_values(candidates[0], encoding="utf-8-sig", interpolate=False)
            if extra.get("RAZORPAY_WEBHOOK_SECRET"):
                os.environ["RAZORPAY_WEBHOOK_SECRET"] = extra["RAZORPAY_WEBHOOK_SECRET"]
