"""Generate app.ico and create Windows Desktop + Startup shortcuts."""

import os
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw

APP_DIR = Path(__file__).resolve().parent
ICO_PATH = APP_DIR / "app.ico"
PYTHONW = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
MAIN_PY = APP_DIR / "main.py"
WATCHER_PY = APP_DIR / "watcher.py"


def build_icon():
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Dark circular badge with cyan glow border
    draw.ellipse((12, 12, 244, 244), fill=(15, 18, 25, 255), outline=(56, 189, 248, 255), width=14)
    # Three colored dots (DeepSeek blue, Codex green, Gemini violet)
    draw.ellipse((58, 102, 102, 146), fill=(56, 189, 248, 255))
    draw.ellipse((106, 66, 150, 110), fill=(52, 211, 153, 255))
    draw.ellipse((154, 102, 198, 146), fill=(167, 139, 250, 255))
    # Progress bar pill at bottom
    draw.rounded_rectangle((64, 168, 192, 192), radius=12, fill=(37, 45, 63, 255))
    draw.rounded_rectangle((64, 168, 164, 192), radius=12, fill=(16, 185, 129, 255))

    img.save(ICO_PATH, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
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
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    print(f"SHORTCUT_CREATED: {lnk_path}")


def _get_special_folder(name: str) -> Path:
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", f"[Environment]::GetFolderPath('{name}')"],
        text=True,
    ).strip()
    return Path(out)


def main():
    build_icon()

    desktop = _get_special_folder("Desktop")
    startup = _get_special_folder("Startup")

    # 1. Desktop shortcut to open AI 额度监控
    create_shortcut(
        lnk_path=desktop / "AI 额度监控.lnk",
        target=PYTHONW,
        arguments=f'"{MAIN_PY}"',
        workdir=APP_DIR,
        icon=ICO_PATH,
        desc="实时查看 DeepSeek、Codex (Plus/Pro)、Gemini Pro 余额与额度",
    )

    # 2. Startup shortcut for the lightweight background watcher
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
