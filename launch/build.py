"""Generate launch posts and silent, captioned Reels from real local Store operations."""

import io
import subprocess
import sys
import tempfile
from pathlib import Path

import imageio_ffmpeg
import qrcode
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from evidence_store import Store
from mongo_db import database_name, get_client, tenant_database_name
from northstar_cards import Card, INK

bot = "Shivannk_Casebot"
qr = qrcode.QRCode(box_size=20, border=4, error_correction=qrcode.constants.ERROR_CORRECT_Q)
qr.add_data("https://t.me/" + bot + "?start=qr")
code = qr.make_image(fill_color="#0a1d27", back_color="white").convert("RGB")
code.save(HERE / "telegram-qr.png")
sky = "#a5d9ff"
green = "#75edc8"
gray = "#b8cbd6"


def face(size, name="segoeuib"):
    return ImageFont.truetype("C:/Windows/Fonts/" + name + ".ttf", size)


def slide(n, title, description, command, card, tall=False):
    h = 1920 if tall else 1350
    page = Image.new("RGB", (1080, h), "#091922")
    d = ImageDraw.Draw(page)
    offset = 230 if tall else 0

    def label(x, y, s, size=34, color="white", style="segoeuib"):
        while face(size, style).getlength(s) > 990 - x:
            size -= 1
        d.text((x, y + offset), s, color, font=face(size, style), anchor="lt")

    d.rounded_rectangle((80, 65 + offset, 134, 119 + offset), 14, green)
    d.line(
        [(92, 99 + offset), (104, 85 + offset), (113, 97 + offset), (123, 82 + offset)],
        fill="#091922",
        width=6,
    )
    label(154, 77, "MySocialAgent", 36)
    label(778, 82, "TELEGRAM", 26, green, "consola")
    d.line((80, 162 + offset, 1000, 162 + offset), "#37505f", 2)
    label(80, 211, n, 30, green, "consola")
    label(80, 286, title, 82, "white", "georgia")
    label(80, 411, description, 40, gray, "segoeui")
    label(80, 502, command, 44, sky, "consola")
    page.paste(card, (90, 606 + offset))
    d.line((80, 1188 + offset, 1000, 1188 + offset), "#37505f", 2)
    label(80, 1240, "@" + bot, 36)
    label(697, 1243, "Link in bio", 32, green)
    return page


def panel(title, rows):
    box = Image.new("RGB", (900, 516), "#0b0f14")
    draw = ImageDraw.Draw(box)
    draw.rounded_rectangle((1, 1, 898, 514), 30, outline="#294050", width=3)
    draw.text((46, 50), title, green, font=face(32, "consola"))
    for i, row in enumerate(rows):
        y = 130 + i * 110
        draw.line((46, y, 853, y), "#294050", 2)
        draw.text((46, y + 24), row, "white", font=face(34, "segoeui"))
    return box


def movie(name, frames):
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(),
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pixel_format",
        "rgb24",
        "-video_size",
        "1080x1920",
        "-framerate",
        "4",
        "-i",
        "-",
        "-vf",
        "fps=24,format=yuv420p",
        "-c:v",
        "libx264",
        "-threads",
        "3",
        "-preset",
        "veryfast",
        "-crf",
        "17",
        "-movflags",
        "+faststart",
        str(HERE / name),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as p:
        for i, frame in enumerate(frames):
            for step in range(16):
                page = frame.copy()
                ImageDraw.Draw(page).rectangle(
                    (80, 1596, 80 + round(920 * (16 * i + step + 1) / (16 * len(frames))), 1603),
                    green,
                )
                p.stdin.write(page.tobytes())
        p.stdin.close()
        if p.wait():
            raise RuntimeError("Video encoding failed")


with tempfile.TemporaryDirectory() as root:
    # Scratch tenant database, dropped at the end: sample data only.
    client = get_client()
    scratch_db = client[tenant_database_name(database_name(), "sandbox-launchbuild")]
    store = Store(scratch_db, "main", Path(root) / "files")
    frames = []
    for i, (status, title, desc) in enumerate(
        [
            ("UNKNOWN", "Start a watchlist.", "Save a handle for a manual check."),
            ("ACTIVE", "Record a change.", "Update the same handle when you check it."),
        ]
    ):
        store.observe("example", status)
        counts = store.monitor_counts()
        card = Card(
            "SOCIAL MONITOR",
            "Example workspace",
            "MANUAL OBSERVATIONS",
            "BASIC",
            "E",
            INK,
            tuple(counts.get(k, 0) for k in ("ACTIVE", "UNKNOWN", "UNAVAILABLE")),
            "BASIC",
            "TODAY",
        )
        args = (
            f"0{i + 1}  /  WATCHLIST",
            title,
            desc,
            "/add @example " + status,
            Image.open(io.BytesIO(card.render())),
        )
        frames.append(slide(*args, tall=True))
        if i == 0:
            slide(*args).save(HERE / "watchlist.png")
    rows = [
        f"@{n}   ·   {s}" for n, s, _ in store.list_monitor_events(limit=100)
    ]
    frames.append(
        slide(
            "03  /  WATCHLIST",
            "See your history.",
            "Review previous observations in Telegram.",
            "/history",
            panel("MANUAL OBSERVATIONS", rows),
            True,
        )
    )
    movie("watchlist.mp4", frames)
    fields = [
        "Original artwork",
        "Portfolio",
        "https://example.org/art",
        "Website",
        "https://example.net/copy",
    ] + [""] * 5
    cid, _ = store.save(fields)
    store.attach(cid, "note.txt", b"Compare the illustrations.")
    files = store.evidence_index(cid)[0]
    import datetime

    bundle = store.package(cid, store.draft(cid, datetime.UTC))
    import zipfile

    with zipfile.ZipFile(io.BytesIO(bundle)) as z:
        outputs = [
            s if not s.startswith("evidence/") else "evidence/  ·  original text file"
            for s in z.namelist()
        ]
    frames = []
    for i, (title, desc, cmd, label, rows) in enumerate(
        [
            (
                "Keep both sources.",
                "Enter the original and the suspected copy.",
                "/newcase",
                "CASE DETAILS",
                [fields[0], fields[2], fields[4]],
            ),
            (
                "Add a file.",
                "Save a note with its own SHA-256 receipt.",
                "My cases   /   Add evidence",
                "ATTACHMENT",
                [files[0], str(files[1]) + " bytes", "SHA-256   " + files[2][:18] + "…"],
            ),
            (
                "Export your case.",
                "Check the hashes and review your draft.",
                "My cases   /   Export ZIP",
                "ZIP CONTENTS",
                outputs,
            ),
        ]
    ):
        args = (f"0{i + 1}  /  CASE FILES", title, desc, cmd, panel(label, rows))
        frames.append(slide(*args, tall=True))
        if i == 2:
            slide(*args).save(HERE / "evidence.png")
    movie("evidence.mp4", frames)
    client.drop_database(scratch_db.name)
    client.close()
