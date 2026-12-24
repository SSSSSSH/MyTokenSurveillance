"""Generate the desktop app / tray icons (icon.ico, icon.png, tray.ico).

Run with a Python that has Pillow installed (the repo .venv has it):

    .venv\\Scripts\\python.exe electron\\scripts\\make_icons.py

Outputs (committed to git, so building normally does not need to re-run this):
    electron/assets/icon.ico   256/128/64/48/32/24/16 px (installer + window icon)
    electron/assets/icon.png   512 px preview
    electron/assets/tray.ico   16/20/24/32/40/48/64 px (system tray icon)

Design: dark rounded square with a semi-circular gauge (teal arc on a slate
track) matching the dashboard cards.
"""

from __future__ import annotations

import os

from PIL import Image, ImageDraw

ASSETS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")

BG = (13, 17, 28, 255)  # dashboard --bg
CARD = (22, 29, 46, 255)  # dashboard --card-bg
TRACK = (42, 53, 75, 255)  # dashboard --gauge-track
ACCENT = (52, 209, 127, 255)  # dashboard --ok-accent
NEEDLE = (237, 241, 248, 255)  # dashboard --text-primary


def draw_icon(size: int) -> Image.Image:
    """Draw the gauge icon at `size` px using 4x supersampling then downscale."""
    scale = 4
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    margin = int(s * 0.04)
    radius = int(s * 0.22)
    d.rounded_rectangle(
        [margin, margin, s - margin, s - margin],
        radius=radius,
        fill=CARD,
        outline=TRACK,
        width=max(2, int(s * 0.03)),
    )

    # Semi-circle gauge geometry: center lower-middle, radius slightly less than half width.
    cx, cy = s / 2, s * 0.66
    r = s * 0.31
    stroke = max(3, int(s * 0.105))

    bbox = [cx - r, cy - r, cx + r, cy + r]
    # Track: full 180 degree arc from 180° to 360° (upper half).
    d.arc(bbox, start=180, end=360, fill=TRACK, width=stroke)
    # Remaining quota: 72% of the arc, drawn from the left end.
    d.arc(bbox, start=180, end=180 + int(180 * 0.72), fill=ACCENT, width=stroke)

    # Center hub + needle pointing to the end of the filled arc.
    hub_r = s * 0.055
    d.ellipse([cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r], fill=NEEDLE)
    import math

    angle = math.radians(180 + 180 * 0.72)
    nx = cx + math.cos(angle) * r * 0.72
    ny = cy + math.sin(angle) * r * 0.72
    d.line([cx, cy, nx, ny], fill=NEEDLE, width=max(2, int(s * 0.045)))
    d.ellipse([cx - hub_r * 0.45, cy - hub_r * 0.45, cx + hub_r * 0.45, cy + hub_r * 0.45], fill=ACCENT)

    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    os.makedirs(ASSETS_DIR, exist_ok=True)

    icon_path = os.path.join(ASSETS_DIR, "icon.ico")
    icon_sizes = [16, 24, 32, 48, 64, 128, 256]
    draw_icon(256).save(icon_path, format="ICO", sizes=[(n, n) for n in icon_sizes])

    tray_path = os.path.join(ASSETS_DIR, "tray.ico")
    draw_icon(64).save(tray_path, format="ICO", sizes=[(n, n) for n in [16, 20, 24, 32, 40, 48, 64]])

    png_path = os.path.join(ASSETS_DIR, "icon.png")
    draw_icon(512).save(png_path, format="PNG")

    for p in (icon_path, tray_path, png_path):
        print(f"wrote {p} ({os.path.getsize(p)} bytes)")


if __name__ == "__main__":
    main()
