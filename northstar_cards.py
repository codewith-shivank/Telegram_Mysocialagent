"""In-memory Telegram photo headers using the palette in ui/monitor.html."""
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

INK, MUTED, BLUE = "#E2E2E6", "#9FACBF", "#A4CAF6"
EDGE, BUTTON = "#242C37", "#232E3C"
GREEN, AMBER, RED = "#22C55E", "#F59E0B", "#EF4444"


@lru_cache(maxsize=16)
def font(size, bold=False, hindi=False):
    win = Path("C:/Windows/Fonts")
    if hindi and (win / "Nirmala.ttc").exists():
        return ImageFont.truetype(win / "Nirmala.ttc", size)
    if (win / "segoeuib.ttf").exists():
        return ImageFont.truetype(win / ("segoeuib.ttf" if bold else "consola.ttf"), size)
    return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSansMono.ttf", size)


@dataclass(frozen=True)
class Card:
    section: str
    title: str
    subtitle: str
    badge: str
    icon: str
    accent: str = GREEN
    stats: tuple = ()
    access: str = ""
    since: str = ""

    def render(self):
        height = 516 if self.stats else 228
        image = Image.new("RGB", (900, height), "#0B0F14")
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((1, 1, 898, height - 2), 30, outline=EDGE, width=3)

        def label(x, y, text, size=28, color=MUTED, bold=False, anchor="lm", limit=None):
            face = font(size, bold, any("\u0900" <= c <= "\u097f" for c in text))
            if limit and face.getlength(text) > limit:
                while text and face.getlength(text + "…") > limit:
                    text = text[:-1]
                text += "…"
            draw.text((x, y), text, font=face, fill=color, anchor=anchor)

        label(40, 52, "MySocialAgent / " + self.section, 24, limit=525)
        width = int(font(26).getlength(self.badge)) + 48
        draw.rounded_rectangle((860 - width, 26, 860, 78), 26, fill=BUTTON, outline=EDGE, width=2)
        label(860 - width / 2, 52, self.badge, 26, self.accent, anchor="mm")
        label(40, 125, self.title, 46 if self.stats else 43, INK, True, limit=682)
        label(40, 181, self.subtitle, limit=680)
        draw.ellipse((750, 91, 860, 201), fill=BUTTON, outline=RED if self.stats else EDGE, width=4)
        if self.section == "ENV RECOVERY":
            draw.ellipse((775, 130, 805, 160), outline=self.accent, width=6)
            draw.line((803, 145, 837, 145, 837, 156), self.accent, 6)
            draw.line((822, 145, 822, 154), self.accent, 6)
        else:
            label(805, 144, self.icon, 42, BLUE if self.stats else self.accent, True, "mm", 94)
        if self.stats:
            draw.ellipse((828, 168, 862, 202), fill=GREEN, outline="#0B0F14", width=6)
            for y in (227, 339):
                draw.line((40, y, 860, y), EDGE, 2)
            for x, key, value in ((40, "FIRST SEEN", self.since), (465, "ACCESS", self.access)):
                label(x, 259, key)
                label(x, 302, value, 34, INK)
            total = sum(self.stats)
            values = (total, *self.stats)
            colors = (INK, GREEN, AMBER, RED)
            end = 40
            for i, key in enumerate(("WATCHING", "LIVE", "UNKNOWN", "DOWN")):
                x = 40 + i * 214
                label(x, 375, key)
                label(x, 424, str(values[i]), 40, colors[i], True, limit=192)
                if i and values[i]:
                    right = 40 + round(sum(values[1:i+1]) * 820 / total)
                    draw.rectangle((end, 469, right, 481), colors[i])
                    end = right
            if not total:
                draw.rounded_rectangle((40, 469, 860, 481), 6, BUTTON)
        stream = BytesIO()
        image.save(stream, "JPEG", quality=94, subsampling=0)
        return stream.getvalue()
