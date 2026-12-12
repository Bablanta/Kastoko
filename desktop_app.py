import json
import os
import sys

import webview


if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
    BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    BUNDLE_DIR = BASE_DIR

CONFIG_FILE = os.path.join(BASE_DIR, "desktop_config.json")
DEFAULT_CONFIG = {
    "url": "http://localhost:8080/index.html",
    "title": "KasToko",
    "width": 1280,
    "height": 800,
    "min_width": 1024,
    "min_height": 700,
}


def ensure_config():
    if os.path.exists(CONFIG_FILE):
        return
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
            f.write("\n")
    except Exception as e:
        print(f"[WARN] Gagal membuat {CONFIG_FILE}: {e}")


def load_config():
    config = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                config.update(data)
        except Exception as e:
            print(f"[WARN] Gagal membaca {CONFIG_FILE}: {e}")
    return config


def resolve_icon():
    for base in (BUNDLE_DIR, BASE_DIR):
        for name in ("default_logo.ico", "logo.ico"):
            path = os.path.join(base, name)
            if os.path.exists(path):
                return path
    return None


def main():
    ensure_config()
    config = load_config()

    url = config.get("url") or DEFAULT_CONFIG["url"]
    if len(sys.argv) > 1 and sys.argv[1].strip():
        url = sys.argv[1].strip()

    title = str(config.get("title") or DEFAULT_CONFIG["title"])
    width = int(config.get("width") or DEFAULT_CONFIG["width"])
    height = int(config.get("height") or DEFAULT_CONFIG["height"])
    min_width = int(config.get("min_width") or DEFAULT_CONFIG["min_width"])
    min_height = int(config.get("min_height") or DEFAULT_CONFIG["min_height"])

    icon = resolve_icon()

    webview.create_window(
        title,
        url=url,
        width=width,
        height=height,
        min_size=(min_width, min_height),
        background_color="#FFFFFF",
        text_select=True,
    )
    webview.start(icon=icon, private_mode=False)


if __name__ == "__main__":
    main()
