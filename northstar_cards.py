"""In-memory Telegram photo headers using the palette in ui/monitor.html."""
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

INK, MUTED, BLUE = "#EDF1F4", "#A7B4BF", "#A4CAF6"
EDGE, BUTTON = "#26313C", "#1A222B"
GREEN, AMBER, RED = "#3FB96F", "#E8A33D", "#E5534B"

# Card surface tokens (see docs/DESIGN.md). The card image, the Telegram
# captions and the web portal share this ink-and-brass ledger identity.
_BG = (10, 13, 17)
_PANEL = (17, 22, 28)
_BRASS = (201, 163, 92)


def _rgb(value):
    return tuple(int(value[i : i + 2], 16) for i in (1, 3, 5))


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
        top, bottom = (13, 17, 23), (7, 10, 14)
        gradient = Image.linear_gradient("L").resize((900, height))
        image = Image.composite(
            Image.new("RGB", (900, height), bottom),
            Image.new("RGB", (900, height), top),
            gradient,
        )
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((14, 14, 886, height - 14), 22, fill=_PANEL, outline=EDGE, width=2)
        glow = Image.new("RGBA", image.size, (0, 0, 0, 0))
        ImageDraw.Draw(glow).ellipse((600, -240, 1040, 220), fill=_BRASS + (26,))
        image = Image.alpha_composite(
            image.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(80))
        )
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((14, 14, 886, height - 14), 22, outline=EDGE, width=2)

        def label(x, y, text, size=28, color=MUTED, bold=False, anchor="lm", limit=None):
            face = font(size, bold, any("\u0900" <= c <= "\u097f" for c in text))
            if limit and face.getlength(text) > limit:
                while text and face.getlength(text + "…") > limit:
                    text = text[:-1]
                text += "…"
            draw.text((x, y), text, font=face, fill=color, anchor=anchor)

        draw.rectangle((40, 41, 44, 63), fill=_BRASS)
        label(58, 52, "MySocialAgent / " + self.section, 24, limit=525)
        width = int(font(26).getlength(self.badge)) + 48
        draw.rounded_rectangle((860 - width, 26, 860, 78), 26, fill=BUTTON, outline=EDGE, width=2)
        label(860 - width / 2, 52, self.badge, 26, self.accent, anchor="mm")
        label(40, 125, self.title, 46 if self.stats else 43, INK, True, limit=682)
        label(40, 181, self.subtitle, limit=680)
        draw.ellipse((750, 91, 860, 201), fill=BUTTON, outline=EDGE, width=3)
        if self.section == "ENV RECOVERY":
            draw.ellipse((775, 130, 805, 160), outline=self.accent, width=6)
            draw.line((803, 145, 837, 145, 837, 156), self.accent, 6)
            draw.line((822, 145, 822, 154), self.accent, 6)
        else:
            label(805, 144, self.icon, 42, BLUE if self.stats else self.accent, True, "mm", 94)
        if self.stats:
            draw.ellipse((828, 168, 862, 202), fill=GREEN, outline="#0A0D11", width=6)
            for y in (227, 339):
                draw.line((40, y, 860, y), EDGE, 2)
            for x, key, value in ((40, "FIRST SEEN", self.since), (465, "ACCESS", self.access)):
                label(x, 259, key)
                label(x, 302, value, 34, INK)
            total = sum(self.stats)
            values = (total, *self.stats)
            colors = (INK, GREEN, AMBER, RED)
            draw.rounded_rectangle((40, 466, 860, 482), 8, fill=BUTTON)
            end = 40
            for i, key in enumerate(("WATCHING", "LIVE", "UNKNOWN", "DOWN")):
                x = 40 + i * 214
                label(x, 375, key)
                label(x, 424, str(values[i]), 40, colors[i], True, limit=192)
                if i and values[i]:
                    right = 40 + round(sum(values[1:i+1]) * 820 / total)
                    draw.rectangle((end, 470, right, 478), colors[i])
                    end = right
        stream = BytesIO()
        image.convert("RGB").save(stream, "JPEG", quality=94, subsampling=0)
        return stream.getvalue()
