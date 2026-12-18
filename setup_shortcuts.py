"""Generate modern supersampled squircle app.ico / tray.png and Windows Desktop + Startup shortcuts."""

import math
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

from proc_utils import hidden_subprocess_kwargs

APP_DIR = Path(__file__).resolve().parent
ICO_PATH = APP_DIR / "app.ico"
TRAY_PNG = APP_DIR / "tray.png"
PYTHONW = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
MAIN_PY = APP_DIR / "main.py"
WATCHER_PY = APP_DIR / "watcher.py"


def _lerp_color(c1, c2, t: float):
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(len(c1)))


def render_modern_icon(size: int = 512) -> Image.Image:
    """Render a crisp Win11 / Apple-style dark obsidian squircle with a glowing telemetry arc."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(size * 0.055)
    radius = int(size * 0.23)

    # 1. Deep obsidian squircle base with subtle top-to-bottom gradient
    base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(base)
    top_col = (20, 27, 45, 255)
    bot_col = (9, 12, 20, 255)
    for y in range(pad, size - pad):
        t = (y - pad) / max(1, (size - 2 * pad))
        col = _lerp_color(top_col, bot_col, t)
        bdraw.line([(pad, y), (size - pad, y)], fill=col)

    # Mask into crisp rounded squircle
    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((pad, pad, size - pad, size - pad), radius=radius, fill=255)
    img.paste(base, (0, 0), mask)

    # Subtle radial ambient glow behind the ring
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    cx, cy = size // 2, size // 2
    gdraw.ellipse((cx - int(size * 0.34), cy - int(size * 0.34), cx + int(size * 0.34), cy + int(size * 0.34)), fill=(56, 189, 248, 42))
    gdraw.ellipse((cx - int(size * 0.10), cy - int(size * 0.32), cx + int(size * 0.36), cy + int(size * 0.20)), fill=(167, 139, 250, 38))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=int(size * 0.09)))
    img.alpha_composite(glow)

    # Re-clip to squircle mask so glow stays inside
    clipped = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    clipped.paste(img, (0, 0), mask)
    img = clipped
    draw = ImageDraw.Draw(img)

    # Subtle glass specular hairline border
    draw.rounded_rectangle(
        (pad + 2, pad + 2, size - pad - 2, size - pad - 2),
        radius=radius - 2,
        outline=(148, 163, 184, 52),
        width=max(2, size // 128),
    )

    # 2. Background telemetry track ring (270 degrees, open at bottom)
    ring_r = size * 0.285
    stroke = max(4, int(size * 0.068))
    start_deg = 135
    total_deg = 270

    def _draw_arc_dots(deg_start, deg_span, steps, color_fn, layer_draw, r_override=None, stroke_override=None):
        rr = r_override or ring_r
        st = stroke_override or stroke
        half = st / 2.0
        for i in range(steps + 1):
            t = i / max(1, steps)
            ang = math.radians(deg_start + deg_span * t)
            px = cx + rr * math.cos(ang)
            py = cy + rr * math.sin(ang)
            c = color_fn(t)
            layer_draw.ellipse((px - half, py - half, px + half, py + half), fill=c)

    # Track
    _draw_arc_dots(start_deg, total_deg, 180, lambda _t: (35, 45, 68, 255), draw)

    # Active glowing gradient arc (cyan -> emerald -> violet, ~82% filled)
    c_cyan = (56, 189, 248, 255)
    c_mint = (52, 211, 153, 255)
    c_violet = (167, 139, 250, 255)

    def _grad(t: float):
        if t < 0.5:
            return _lerp_color(c_cyan, c_mint, t * 2.0)
        return _lerp_color(c_mint, c_violet, (t - 0.5) * 2.0)

    arc_glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ag_draw = ImageDraw.Draw(arc_glow)
    _draw_arc_dots(start_deg, total_deg * 0.82, 160, _grad, ag_draw, stroke_override=int(stroke * 1.45))
    arc_glow = arc_glow.filter(ImageFilter.GaussianBlur(radius=int(size * 0.032)))
    img.alpha_composite(arc_glow)

    draw = ImageDraw.Draw(img)
    _draw_arc_dots(start_deg, total_deg * 0.82, 220, _grad, draw)

    # 3. Crisp minimalist 4-point AI spark glyph in center
    s = size * 0.135
    inner = s * 0.30
    spark = [
        (cx, cy - s),
        (cx + inner, cy - inner),
        (cx + s, cy),
        (cx + inner, cy + inner),
        (cx, cy + s),
        (cx - inner, cy + inner),
        (cx - s, cy),
        (cx - inner, cy - inner),
    ]
    draw.polygon(spark, fill=(248, 250, 252, 255))

    # Small accent indicator dot at bottom opening
    dot_r = size * 0.028
    dot_y = cy + ring_r * 0.92
    draw.ellipse((cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r), fill=(56, 189, 248, 255))

    return img


def build_icon():
    hi = render_modern_icon(512)
    hi.save(
        ICO_PATH,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    tray_img = hi.resize((64, 64), Image.Resampling.LANCZOS)
    tray_img.save(TRAY_PNG, format="PNG")
    print(f"ICON_CREATED: {ICO_PATH}")


def create_shortcut(lnk_path: Path, target: Path, arguments: str, workdir: Path, icon: Path, desc: str):
    ps = f"""
$sh = New-Object -ComObject WScript.Shell
$sc = $sh.CreateShortcut("{lnk_path}")
$sc.TargetPath = "{target}"
$sc.Arguments = '{arguments}'
$sc.WorkingDirectory = "{workdir}"
$sc.IconLocation = "{icon},0"
$sc.Description = "{desc}"
$sc.Save()
"""
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, **hidden_subprocess_kwargs())
    print(f"SHORTCUT_CREATED: {lnk_path}")


def _get_special_folder(name: str) -> Path:
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", f"[Environment]::GetFolderPath('{name}')"],
        text=True,
        **hidden_subprocess_kwargs(),
    ).strip()
    return Path(out)


def main():
    build_icon()

    desktop = _get_special_folder("Desktop")
    startup = _get_special_folder("Startup")

    create_shortcut(
        lnk_path=desktop / "AI 额度监控.lnk",
        target=PYTHONW,
        arguments=f'"{MAIN_PY}"',
        workdir=APP_DIR,
        icon=ICO_PATH,
        desc="实时查看 DeepSeek、Codex、Gemini、Claude 等多平台余额、额度与 Token 消耗",
    )

    create_shortcut(
        lnk_path=startup / "AIQuotaWatcher.lnk",
        target=PYTHONW,
        arguments=f'"{WATCHER_PY}"',
        workdir=APP_DIR,
        icon=ICO_PATH,
        desc="打开 DSH / 反重力 / ChatGPT / Codex 时自动启动 AI 额度监控",
    )


if __name__ == "__main__":
    main()
