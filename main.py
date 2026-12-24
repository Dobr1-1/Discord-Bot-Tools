from __future__ import annotations

import base64
import json
import math
import os
import queue
import random
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from io import BytesIO
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import requests
import tkinter as tk
from tkinter import filedialog, messagebox, ttk, font as tkfont

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps, ImageTk

from core import analyze_source_path, is_newer_version, login_required, score_label

APP_NAME = "Discord Bot Tools"
APP_VERSION = "1.3.0"
SERVER_INVITE = "https://discord.gg/KfS5JTfSUJ"
REDIRECT_URI = "http://127.0.0.1:8765/callback"
API_BASE = "https://discord.com/api/v10"

# Frosted midnight-glass theme: cool navy surfaces, lilac accents and soft highlights.
BG = "#101629"            # Opaque app surfaces; no window translucency.
SIDEBAR = "#090f20"
CARD = "#121b31"           # Solid, high-contrast panels over the wallpaper.
CARD_2 = "#1b2946"
BLUE = "#987dff"
BLUE_LIGHT = "#d7ceff"
WHITE = "#f5f6ff"
MUTED = "#b1bbd2"
GREEN = "#69ddb9"
RED = "#ff789d"
ORANGE = "#f4c27b"
BORDER = "#52658a"
FONT_FAMILY = "Segoe UI"
ASSET_BACKGROUND = Path("assets") / "winter_minecraft_background.png"


def resource_path(relative: str | Path) -> Path:
    """Resolve bundled assets both in source mode and PyInstaller one-file builds."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative


def app_data_dir() -> Path:
    if os.name == "nt" and os.getenv("APPDATA"):
        base = Path(os.environ["APPDATA"])
    else:
        base = Path.home() / ".config"
    target = base / "DiscordBotTools"
    target.mkdir(parents=True, exist_ok=True)
    return target


CONFIG_PATH = app_data_dir() / "config.json"


def load_config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("bots", [])
            data.setdefault("profile", None)
            data.setdefault("oauth_client_id", "")
            data.setdefault("github_repo", "")
            return data
    except Exception:
        pass
    return {"bots": [], "profile": None, "oauth_client_id": "", "github_repo": ""}


def save_config(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = CONFIG_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(CONFIG_PATH)


# Bot monitor secrets are protected with Windows DPAPI in the Windows build.
def protect_secret(secret: str) -> str:
    if os.name != "nt":
        # Development fallback only. The supported Windows build uses DPAPI.
        return "dev:" + base64.urlsafe_b64encode(secret.encode("utf-8")).decode("ascii")
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    raw = secret.encode("utf-8")
    buffer = ctypes.create_string_buffer(raw)
    source = DATA_BLOB(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    target = DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    if not crypt32.CryptProtectData(ctypes.byref(source), "Discord Bot Tools", None, None, None, 0, ctypes.byref(target)):
        raise OSError("Не удалось защитить ключ мониторинга через Windows DPAPI.")
    try:
        encrypted = ctypes.string_at(target.pbData, target.cbData)
        return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


def unprotect_secret(value: str) -> str:
    if value.startswith("dev:") and os.name != "nt":
        return base64.urlsafe_b64decode(value[4:].encode("ascii")).decode("utf-8")
    if not value.startswith("dpapi:") or os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    raw = base64.b64decode(value[6:])
    buffer = ctypes.create_string_buffer(raw)
    source = DATA_BLOB(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    target = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target)):
        return ""
    try:
        return ctypes.string_at(target.pbData, target.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


def avatar_url(profile: dict) -> str:
    avatar = profile.get("avatar")
    user_id = profile.get("id", "")
    if avatar and user_id:
        ext = "gif" if str(avatar).startswith("a_") else "png"
        return f"https://cdn.discordapp.com/avatars/{user_id}/{avatar}.{ext}?size=512"
    try:
        discriminator = int(profile.get("discriminator", 0) or 0)
        if discriminator == 0 and user_id:
            discriminator = (int(user_id) >> 22) % 6
    except Exception:
        discriminator = 0
    return f"https://cdn.discordapp.com/embed/avatars/{discriminator % 6}.png?size=512"


def make_avatar_image(raw_bytes: bytes, size: int = 128) -> Image.Image:
    """Create a crisp circular Discord avatar with a subtle lavender ring."""
    diameter = max(72, int(size) - 8)
    source = Image.open(BytesIO(raw_bytes))
    try:
        source.seek(0)  # Animated Discord avatars are represented by their first frame.
    except Exception:
        pass
    source = ImageOps.fit(
        source.convert("RGBA"),
        (diameter, diameter),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    )
    mask = Image.new("L", (diameter, diameter), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    source.putalpha(mask)

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    draw.ellipse((0, 0, size - 1, size - 1), fill="#9c8aff")
    canvas.alpha_composite(source, ((size - diameter) // 2, (size - diameter) // 2))
    return canvas


class OAuthCallbackHandler(BaseHTTPRequestHandler):
    result_queue: queue.Queue | None = None

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        values = urllib.parse.parse_qs(parsed.query)
        if parsed.path != "/callback":
            self.send_error(404)
            return
        payload = {
            "code": values.get("code", [""])[0],
            "state": values.get("state", [""])[0],
            "error": values.get("error", [""])[0],
            "iss": values.get("iss", [""])[0],
        }
        if self.result_queue is not None:
            self.result_queue.put(payload)
        body = b"<html><body style='font-family:Segoe UI;background:#0b1220;color:white;text-align:center;padding:60px'><h2>Discord Bot Tools</h2><p>Authorization received. You can return to the app.</p></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


class AddBotDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.result = None
        self.title("Добавить бота")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.geometry("520x330")
        self._build()

    def _build(self):
        tk.Label(self, text="Добавить бота в мониторинг", bg=BG, fg=WHITE, font=(FONT_FAMILY, 16, "bold")).pack(anchor="w", padx=24, pady=(22, 6))
        tk.Label(self, text="Приложение не просит Bot Token. Используется защищённый ключ health-endpoint.", bg=BG, fg=MUTED, font=(FONT_FAMILY, 9), wraplength=460, justify="left").pack(anchor="w", padx=24, pady=(0, 14))
        self.name = self._field("Название бота", "Например, Social Bot")
        self.url = self._field("Адрес мониторинга", "https://ваш-домен/health")
        self.secret = self._field("Ключ BOTTOOLS_SECRET", "Секретный ключ", show="•")
        tk.Label(self, text="Нужен companion-файл monitor_agent.py из комплекта приложения.", bg=BG, fg=MUTED, font=(FONT_FAMILY, 8)).pack(anchor="w", padx=24, pady=(8, 0))
        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", padx=24, pady=20)
        tk.Button(row, text="Отмена", command=self.destroy, bg=CARD_2, fg=WHITE, relief="flat", padx=18, pady=9, cursor="hand2").pack(side="right", padx=(8, 0))
        tk.Button(row, text="Добавить", command=self._save, bg=BLUE, fg="white", relief="flat", padx=18, pady=9, cursor="hand2").pack(side="right")

    def _field(self, label, placeholder, show=None):
        frame = tk.Frame(self, bg=BG)
        frame.pack(fill="x", padx=24, pady=5)
        tk.Label(frame, text=label, bg=BG, fg=MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(0, 4))
        entry = tk.Entry(frame, bg=CARD, fg=WHITE, insertbackground=WHITE, relief="flat", font=(FONT_FAMILY, 10), show=show)
        entry.pack(fill="x", ipady=8)
        entry.insert(0, placeholder)
        entry.bind("<FocusIn>", lambda _e, w=entry, p=placeholder: w.delete(0, "end") if w.get() == p else None)
        return entry

    def _save(self):
        name = self.name.get().strip()
        url = self.url.get().strip()
        secret = self.secret.get().strip()
        if not name or not url or not secret:
            messagebox.showwarning("Не всё заполнено", "Укажи название, URL и ключ мониторинга.", parent=self)
            return
        parsed = urllib.parse.urlparse(url)
        local_hosts = {"127.0.0.1", "localhost"}
        secure = parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in local_hosts)
        if not secure or not parsed.netloc or not parsed.path.rstrip("/").endswith("health"):
            messagebox.showwarning("Неверный URL", "Укажи HTTPS-адрес вида https://домен/health. HTTP разрешён только для localhost.", parent=self)
            return
        try:
            protected = protect_secret(secret)
        except Exception as exc:
            messagebox.showerror("Ошибка защиты ключа", str(exc), parent=self)
            return
        self.result = {"id": secrets.token_hex(8), "name": name, "url": url, "secret": protected}
        self.destroy()


class DiscordBotToolsApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.config_data = load_config()
        self.monitor_data: dict[str, dict] = {}
        self._monitor_after_id = None
        self.last_analysis: dict | None = None
        # A fresh Discord OAuth2 login is required every time the application starts.
        self.is_authenticated = False
        self._login_in_progress = False
        self._update_check_in_progress = False
        self.update_status_var = tk.StringVar(value="Обновления ещё не проверялись.")
        self.title(f"{APP_NAME} · v{APP_VERSION}")
        self.geometry("1320x820")
        self.minsize(1050, 700)
        self.configure(bg=BG)
        self._background_after_id = None
        self._background_redraw_after_id = None
        self._snow_flakes: list[dict] = []
        self._background_layers: list[dict] = []
        self._parallax_target = [0.0, 0.0]
        self._parallax_current = [0.0, 0.0]
        self._wallpaper_source = self._load_wallpaper_source()
        self._snow_sprites = []
        self.avatar_image = None
        self.font_family = self._resolve_font_family()
        global FONT_FAMILY
        FONT_FAMILY = self.font_family
        self._snow_sprites = self._build_snow_sprites()
        # The window is deliberately fully opaque; the Minecraft image is a
        # real raster background and the information cards stay solid.
        try:
            self.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        self._style()
        self._layout()
        self.show_login_screen()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _show_native_backdrop(self):
        """Ask Windows 11 for a subtle Mica backdrop when the OS supports it."""
        if os.name != "nt":
            return
        try:
            import ctypes
            hwnd = self.winfo_id()
            value = ctypes.c_int(2)  # DWMSBT_MAINWINDOW
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 38, ctypes.byref(value), ctypes.sizeof(value)
            )
            dark = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark)
            )
        except Exception:
            # Older Windows versions simply keep the custom dark background.
            pass

    def _resolve_font_family(self) -> str:
        """Choose a clean UI font available on the current system."""
        try:
            installed = set(tkfont.families(self))
        except Exception:
            installed = set()
        for candidate in ("Segoe UI Variable Text", "Segoe UI", "Aptos", "Noto Sans", "Arial"):
            if not installed or candidate in installed:
                return candidate
        return "TkDefaultFont"

    def _load_wallpaper_source(self) -> Image.Image:
        path = resource_path(ASSET_BACKGROUND)
        try:
            return Image.open(path).convert("RGB")
        except Exception:
            # Keep a safe fallback if the asset is missing from a manually copied build.
            fallback = Image.new("RGB", (1600, 900), "#11172b")
            draw = ImageDraw.Draw(fallback)
            draw.ellipse((1000, -200, 1800, 600), fill="#2b2852")
            draw.rectangle((0, 650, 1600, 900), fill="#151c36")
            return fallback

    def _build_snow_sprites(self):
        """Create reusable soft snow sprites: distant specks, mid flakes and near streaks."""
        sprites = []
        variants = [
            (4, 6, 0.7, 105),
            (6, 11, 1.0, 145),
            (8, 19, 1.5, 190),
        ]
        for width, height, blur, alpha in variants:
            base = Image.new("RGBA", (width * 3, height * 3), (0, 0, 0, 0))
            glow = Image.new("RGBA", base.size, (0, 0, 0, 0))
            gd = ImageDraw.Draw(glow)
            cx, cy = base.width // 2, base.height // 2
            gd.ellipse((cx-width, cy-height, cx+width, cy+height), fill=(220, 235, 255, alpha // 2))
            glow = glow.filter(ImageFilter.GaussianBlur(blur * 1.8))
            base.alpha_composite(glow)
            core = Image.new("RGBA", base.size, (0, 0, 0, 0))
            cd = ImageDraw.Draw(core)
            if height >= 15:
                cd.line((cx, cy-height//2, cx, cy+height//2), fill=(247, 250, 255, alpha), width=max(1, width//3))
                cd.ellipse((cx-1, cy-2, cx+2, cy+2), fill=(255, 255, 255, min(255, alpha+45)))
            else:
                cd.ellipse((cx-width//2, cy-height//2, cx+width//2, cy+height//2), fill=(248, 251, 255, min(255, alpha+40)))
            core = core.filter(ImageFilter.GaussianBlur(blur))
            base.alpha_composite(core)
            for angle in (-24, -8, 8, 24):
                rotated = base.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
                sprites.append(ImageTk.PhotoImage(rotated, master=self))
        return sprites

    def _render_wallpaper_layer(self, layer: dict, width: int | None = None, height: int | None = None):
        canvas = layer.get("canvas")
        if canvas is None or not canvas.winfo_exists():
            return
        width = max(160, int(width or canvas.winfo_width() or 1100))
        height = max(100, int(height or canvas.winfo_height() or 700))
        target_size = (width + 36, height + 28)
        image = ImageOps.fit(self._wallpaper_source, target_size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.48))
        image = ImageEnhance.Color(image).enhance(0.88)
        image = ImageEnhance.Brightness(image).enhance(0.70)
        # A dark, baked-in grading improves contrast without making the window transparent.
        shade = Image.new("RGBA", image.size, (5, 9, 24, 58))
        image = Image.alpha_composite(image.convert("RGBA"), shade)
        photo = ImageTk.PhotoImage(image, master=self)
        canvas.delete("wallpaper")
        layer["photo"] = photo
        layer["image_id"] = canvas.create_image(width / 2, height / 2, image=photo, tags=("wallpaper",))
        canvas.tag_lower("wallpaper")
        layer["width"] = width
        layer["height"] = height

        # Build snow again only when viewport size changes; each flake is a soft sprite.
        canvas.delete("snow")
        flakes = []
        area = width * height
        count = int(max(16, min(165, area / 7800)) * layer.get("density", 1.0))
        count = max(8, min(180, count))
        for _ in range(count):
            tier = random.choices((0, 1, 2), weights=(0.47, 0.36, 0.17), k=1)[0]
            angle = random.randrange(4)
            sprite_index = tier * 4 + angle
            x = random.uniform(-8, width + 8)
            y = random.uniform(-height * 0.1, height)
            speed_ranges = ((0.38, 0.95), (0.85, 1.75), (1.55, 2.8))
            drift_ranges = ((-0.12, 0.12), (-0.28, 0.28), (-0.52, 0.52))
            item = canvas.create_image(x, y, image=self._snow_sprites[sprite_index], tags=("snow",))
            flakes.append({
                "id": item, "x": x, "y": y, "tier": tier,
                "speed": random.uniform(*speed_ranges[tier]),
                "drift": random.uniform(*drift_ranges[tier]),
                "phase": random.uniform(0, math.tau),
                "sprite": sprite_index,
            })
        layer["flakes"] = flakes

    def _create_wallpaper_layer(self, parent, density: float = 1.0, canvas_is_parent: bool = False) -> dict:
        if canvas_is_parent:
            canvas = parent
        else:
            canvas = tk.Canvas(parent, bg=BG, highlightthickness=0, bd=0)
            canvas.place(x=0, y=0, relwidth=1, relheight=1)
            canvas.tk.call("lower", canvas._w)
        layer = {"canvas": canvas, "density": density, "photo": None, "image_id": None, "flakes": [], "parallax": 1.0}
        self._background_layers.append(layer)

        def on_resize(event):
            if event.widget is canvas:
                size = (event.width, event.height)
            else:
                size = (canvas.winfo_width(), canvas.winfo_height())
            if size[0] < 80 or size[1] < 60:
                return
            if layer.get("size") != size:
                layer["size"] = size
                self.after_idle(lambda l=layer, w=size[0], h=size[1]: self._render_wallpaper_layer(l, w, h))

        canvas.bind("<Configure>", on_resize, add="+")
        if not canvas_is_parent:
            parent.bind("<Destroy>", lambda event, l=layer: self._drop_wallpaper_layer(l) if event.widget is parent else None, add="+")
        self.after_idle(lambda l=layer: self._render_wallpaper_layer(l))
        return layer

    def _drop_wallpaper_layer(self, layer: dict):
        if layer in self._background_layers:
            self._background_layers.remove(layer)

    def _draw_backdrop(self, width: int | None = None, height: int | None = None):
        """Refresh the winter wallpaper on the base page canvas."""
        layer = getattr(self, "_base_background_layer", None)
        if layer:
            self._render_wallpaper_layer(layer, width, height)

    def _apply_wallpaper(self, parent, density: float = 1.0):
        """Put a non-transparent scenic image and independent snowfall behind a page section."""
        return self._create_wallpaper_layer(parent, density=density)

    def _on_background_configure(self, event):
        if event.widget is not self:
            return
        if self._background_redraw_after_id is not None:
            try:
                self.after_cancel(self._background_redraw_after_id)
            except Exception:
                pass
        self._background_redraw_after_id = self.after(140, self._redraw_backdrop_from_size)

    def _redraw_backdrop_from_size(self):
        self._background_redraw_after_id = None
        if self.winfo_exists():
            self._draw_backdrop(self.page_background_canvas.winfo_width(), self.page_background_canvas.winfo_height())

    def _on_mouse_motion(self, event):
        try:
            width = max(1, self.winfo_width())
            height = max(1, self.winfo_height())
            x = event.x_root - self.winfo_rootx()
            y = event.y_root - self.winfo_rooty()
            nx = (x - width / 2) / (width / 2)
            ny = (y - height / 2) / (height / 2)
            self._parallax_target = [max(-1.0, min(1.0, nx)) * 8.0, max(-1.0, min(1.0, ny)) * 5.0]
        except Exception:
            pass

    def _animate_backdrop(self):
        if not self.winfo_exists():
            return
        for index in (0, 1):
            self._parallax_current[index] += (self._parallax_target[index] - self._parallax_current[index]) * 0.055

        alive_layers = []
        for layer in self._background_layers:
            canvas = layer.get("canvas")
            if canvas is None:
                continue
            try:
                if not canvas.winfo_exists():
                    continue
                width = max(1, canvas.winfo_width())
                height = max(1, canvas.winfo_height())
            except tk.TclError:
                continue
            alive_layers.append(layer)
            image_id = layer.get("image_id")
            if image_id:
                factor = layer.get("parallax", 1.0)
                canvas.coords(image_id, width / 2 + self._parallax_current[0] * factor,
                              height / 2 + self._parallax_current[1] * factor)
            wind = math.sin(time.monotonic() * 0.22) * 0.18
            for flake in layer.get("flakes", []):
                flake["phase"] += 0.018 + flake["tier"] * 0.006
                gust = math.sin(flake["phase"]) * (0.10 + flake["tier"] * 0.14)
                flake["x"] += flake["drift"] + gust + wind * (0.6 + flake["tier"] * 0.35)
                flake["y"] += flake["speed"]
                if flake["y"] > height + 18:
                    flake["y"] = random.uniform(-28, -8)
                    flake["x"] = random.uniform(-8, width + 8)
                if flake["x"] < -18:
                    flake["x"] = width + 16
                elif flake["x"] > width + 18:
                    flake["x"] = -16
                canvas.coords(flake["id"], flake["x"], flake["y"])
        self._background_layers = alive_layers
        self._background_after_id = self.after(33, self._animate_backdrop)

    def _style(self):
        self.option_add("*Font", (FONT_FAMILY, 9))
        self.option_add("*Button.highlightThickness", 0)
        self.option_add("*Button.borderWidth", 0)
        self.option_add("*Entry.highlightThickness", 0)
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Treeview", background=CARD, foreground=WHITE, fieldbackground=CARD, rowheight=36, borderwidth=0, font=(FONT_FAMILY, 9))
        style.configure("Treeview.Heading", background=CARD_2, foreground=BLUE_LIGHT, relief="flat", font=(FONT_FAMILY, 9, "bold"))
        style.map("Treeview", background=[("selected", "#23416a")], foreground=[("selected", WHITE)])

    def _layout(self):
        self.root_background_canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.root_background_canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self.tk.call("lower", self.root_background_canvas._w)

        # The app stays opaque. The wallpaper is a normal image on a canvas;
        # snowfall is rendered behind controls and cannot intercept clicks.
        self.bind("<Motion>", self._on_mouse_motion, add="+")
        self.bind("<Configure>", self._on_background_configure, add="+")

        self.sidebar = tk.Frame(self, bg=SIDEBAR, width=220)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        brand = tk.Frame(self.sidebar, bg=SIDEBAR)
        brand.pack(fill="x", padx=20, pady=(26, 34))
        tk.Label(brand, text="✦", bg=SIDEBAR, fg=BLUE, font=(FONT_FAMILY, 29, "bold")).pack(side="left")
        brand_text = tk.Frame(brand, bg=SIDEBAR)
        brand_text.pack(side="left", padx=9)
        tk.Label(brand_text, text="Discord Bot", bg=SIDEBAR, fg=WHITE, font=(FONT_FAMILY, 14, "bold")).pack(anchor="w")
        tk.Label(brand_text, text="TOOLS  •  CONTROL CENTER", bg=SIDEBAR, fg=BLUE_LIGHT, font=(FONT_FAMILY, 7, "bold")).pack(anchor="w")

        self.nav_buttons = {}
        for title, symbol in [("Главная", "⌂"), ("Боты", "◉"), ("Проверка", "✓"), ("Настройки", "⚙")]:
            button = tk.Button(self.sidebar, text=f"  {symbol}     {title}", anchor="w", command=lambda t=title: self.show_page(t), state="disabled", bg=SIDEBAR, fg=MUTED, activebackground=CARD_2, activeforeground=WHITE, relief="flat", bd=0, font=(FONT_FAMILY, 10), padx=16, pady=13, cursor="hand2", disabledforeground="#526783")
            button.pack(fill="x", padx=12, pady=3)
            self.nav_buttons[title] = button

        bottom = tk.Frame(self.sidebar, bg=SIDEBAR)
        bottom.pack(side="bottom", fill="x", padx=18, pady=20)
        tk.Label(bottom, text="ВАШЕ ПРОСТРАНСТВО", bg=SIDEBAR, fg=MUTED, font=(FONT_FAMILY, 7, "bold")).pack(anchor="w")
        tk.Label(bottom, text="Discord-ботов  ✦", bg=SIDEBAR, fg=BLUE_LIGHT, font=(FONT_FAMILY, 10, "bold")).pack(anchor="w")
        tk.Label(bottom, text=f"VERSION {APP_VERSION}", bg=SIDEBAR, fg="#8b9abd", font=(FONT_FAMILY, 7, "bold")).pack(anchor="w", pady=(10, 0))

        self.main_area = tk.Frame(self, bg=BG)
        self.main_area.pack(side="left", fill="both", expand=True)
        self.page_frame = tk.Frame(self.main_area, bg=BG)
        self.page_frame.pack(fill="both", expand=True)
        self.page_background_canvas = tk.Canvas(self.page_frame, bg=BG, highlightthickness=0, bd=0)
        self.page_background_canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self.page_frame.tk.call("lower", self.page_background_canvas._w)
        self.background_canvas = self.page_background_canvas
        self.snow_canvas = self.page_background_canvas
        self._base_background_layer = self._create_wallpaper_layer(self.page_background_canvas, density=0.10, canvas_is_parent=True)
        self._background_after_id = self.after(33, self._animate_backdrop)

    def _clear_page(self):
        for widget in self.page_frame.winfo_children():
            if widget is getattr(self, "page_background_canvas", None):
                continue
            widget.destroy()

    def show_login_screen(self):
        """The only page available before the user completes Discord OAuth2."""
        self._clear_page()
        for button in self.nav_buttons.values():
            button.configure(state="disabled", bg=SIDEBAR, fg=MUTED)
        wrapper = tk.Frame(self.page_frame, bg=BG)
        self._apply_wallpaper(wrapper, density=0.9)
        wrapper.place(relx=0.5, rely=0.48, anchor="center", relwidth=0.78)
        card = self._card(wrapper)
        card.pack(fill="x")
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="x", padx=34, pady=32)
        tk.Label(inner, text="◈  DISCORD BOT TOOLS", bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 11, "bold")).pack(anchor="center", pady=(0, 12))
        tk.Label(inner, text="Вход через Discord обязателен", bg=CARD, fg=WHITE, font=(FONT_FAMILY, 21, "bold")).pack(anchor="center")
        tk.Label(inner, text="Авторизуйся в Discord, чтобы открыть мониторинг, профиль и анализатор.\nПриложение использует только разрешение identify и не просит пароль.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 10), justify="center").pack(anchor="center", pady=(10, 16))
        tk.Label(inner, text="Application ID / Client ID (не Bot Token и не ID бота)", bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 9, "bold")).pack(anchor="w")
        self.login_client_entry = tk.Entry(inner, bg=CARD_2, fg=WHITE, insertbackground=WHITE, relief="flat", font=(FONT_FAMILY, 11))
        self.login_client_entry.pack(fill="x", ipady=10, pady=(6, 8))
        self.login_client_entry.insert(0, self.config_data.get("oauth_client_id", ""))
        tk.Label(inner, text="Где взять ID: Developer Portal → выбери приложение → General Information → Application ID.\nЗатем в OAuth2 добавь Redirect URI точно как ниже:", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8), justify="center").pack(anchor="center", pady=(7, 4))
        tk.Label(inner, text=REDIRECT_URI, bg=CARD_2, fg=BLUE_LIGHT, font=("Consolas", 9, "bold")).pack(anchor="center", ipadx=12, ipady=7, pady=(0, 12))
        self.login_status_label = tk.Label(inner, text="Без авторизации разделы приложения заблокированы.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9), wraplength=650, justify="center")
        self.login_status_label.pack(anchor="center", pady=(0, 12))
        self.login_button = tk.Button(inner, text="Войти через Discord", command=self.login_from_gate, bg=BLUE, fg="white", relief="flat", padx=24, pady=12, cursor="hand2", font=(FONT_FAMILY, 10, "bold"))
        self.login_button.pack(anchor="center")
        tk.Button(inner, text="Открыть Discord Developer Portal", command=lambda: webbrowser.open("https://discord.com/developers/applications"), bg=CARD, fg=BLUE_LIGHT, relief="flat", cursor="hand2", font=(FONT_FAMILY, 8, "underline")).pack(anchor="center", pady=(12, 0))

    def login_from_gate(self):
        client_id = self.login_client_entry.get().strip()
        if not client_id or not client_id.isdigit():
            messagebox.showwarning("Нужен Client ID", "Вставь числовой Application / Client ID из Discord Developer Portal.")
            return
        self.config_data["oauth_client_id"] = client_id
        save_config(self.config_data)
        self.discord_login()

    def _complete_login(self):
        self._login_in_progress = False
        self.is_authenticated = True
        for button in self.nav_buttons.values():
            button.configure(state="normal")
        self.show_page("Главная")
        self.after(500, self.refresh_monitors)
        self.after(1500, self.check_updates)
        messagebox.showinfo("Discord подключён", "Вход выполнен. Все разделы Discord Bot Tools разблокированы.")

    def logout(self):
        self.is_authenticated = False
        self._login_in_progress = False
        if self._monitor_after_id is not None:
            try:
                self.after_cancel(self._monitor_after_id)
            except Exception:
                pass
            self._monitor_after_id = None
        self.config_data["profile"] = None
        save_config(self.config_data)
        for button in self.nav_buttons.values():
            button.configure(state="disabled", bg=SIDEBAR, fg=MUTED)
        self.monitor_data.clear()
        self.show_login_screen()

    def _header(self, title: str, subtitle: str):
        top = tk.Frame(self.page_frame, bg=BG)
        self._apply_wallpaper(top, density=0.18)
        top.pack(fill="x", padx=34, pady=(28, 20))
        tk.Label(top, text=title, bg=BG, fg=WHITE, font=(FONT_FAMILY, 22, "bold")).pack(anchor="w")
        tk.Label(top, text=subtitle, bg=BG, fg=MUTED, font=(FONT_FAMILY, 10)).pack(anchor="w", pady=(4, 0))
        profile = self.config_data.get("profile")
        right = tk.Frame(top, bg=BG)
        right.place(relx=1, rely=0.15, anchor="ne")
        if profile:
            name = profile.get("global_name") or profile.get("username") or "Discord user"
            tk.Label(right, text=f"●  {name}", bg=BG, fg=BLUE_LIGHT, font=(FONT_FAMILY, 9, "bold")).pack(anchor="e")
        else:
            tk.Label(right, text="Discord не подключён", bg=BG, fg=MUTED, font=(FONT_FAMILY, 9)).pack(anchor="e")

    def _card(self, parent, **kwargs):
        frame = tk.Frame(parent, bg=CARD, highlightbackground="#46577d", highlightthickness=1, **kwargs)
        return frame

    def show_page(self, page: str):
        if login_required(self.is_authenticated):
            self.show_login_screen()
            return
        self._clear_page()
        for name, button in self.nav_buttons.items():
            button.configure(bg=CARD_2 if name == page else SIDEBAR, fg=WHITE if name == page else MUTED)
        if page == "Главная":
            self._home_page()
        elif page == "Боты":
            self._bots_page()
        elif page == "Проверка":
            self._check_page()
        else:
            self._settings_page()

    def _profile_card(self, parent):
        card = self._card(parent)
        profile = self.config_data.get("profile")
        card.pack(side="left", fill="both", expand=True, padx=(0, 10))
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="both", expand=True, padx=20, pady=18)
        tk.Label(inner, text="ПРОФИЛЬ DISCORD", bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 8, "bold")).pack(anchor="w")
        if profile:
            user = profile.get("global_name") or profile.get("username") or "Discord user"
            username = "@" + profile.get("username", "user")
            row = tk.Frame(inner, bg=CARD)
            row.pack(fill="x", pady=(14, 8))
            avatar_frame = tk.Frame(row, bg=CARD, width=128, height=128)
            avatar_frame.pack(side="left", padx=(0, 14))
            avatar_frame.pack_propagate(False)
            avatar_label = tk.Label(avatar_frame, text="◉", bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 23, "bold"), relief="flat", bd=0)
            avatar_label.pack(fill="both", expand=True)
            self._load_avatar(profile, avatar_label)
            names = tk.Frame(row, bg=CARD)
            names.pack(side="left")
            tk.Label(names, text=user, bg=CARD, fg=WHITE, font=(FONT_FAMILY, 15, "bold")).pack(anchor="w")
            tk.Label(names, text=username, bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w")
            tk.Label(inner, text=f"ID: {profile.get('id', '—')}", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8)).pack(anchor="w", pady=(6, 8))
            tk.Button(inner, text="Переподключить Discord", command=self.discord_login, bg=CARD_2, fg=WHITE, relief="flat", padx=14, pady=7, cursor="hand2").pack(anchor="w", pady=(0, 6))
            tk.Button(inner, text="Выйти из аккаунта", command=self.logout, bg=CARD_2, fg=RED, relief="flat", padx=14, pady=7, cursor="hand2").pack(anchor="w")
        else:
            tk.Label(inner, text="Подключи аккаунт, чтобы", bg=CARD, fg=WHITE, font=(FONT_FAMILY, 12, "bold")).pack(anchor="w", pady=(18, 3))
            tk.Label(inner, text="показывать аватар и имя пользователя.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(0, 12))
            tk.Button(inner, text="Войти через Discord", command=self.discord_login, bg=BLUE, fg="white", relief="flat", padx=15, pady=9, cursor="hand2").pack(anchor="w")
        return card


    def _load_avatar(self, profile: dict, label):
        """Load a full-resolution avatar; avoid the old 3-pixel label width bug."""
        url = avatar_url(profile)
        def worker():
            try:
                response = requests.get(url, timeout=(5, 12), headers={"User-Agent": "DiscordBotTools/1.3.0"})
                response.raise_for_status()
                avatar = make_avatar_image(response.content, size=128)
                def apply_image():
                    try:
                        photo = ImageTk.PhotoImage(avatar)
                        self.avatar_image = photo  # Keep a strong reference or Tk drops the image.
                        label.configure(image=photo, text="")
                    except (tk.TclError, RuntimeError):
                        # The profile page may have been replaced while the download was running.
                        pass
                if self.winfo_exists():
                    self.after(0, apply_image)
            except Exception:
                # Keep the clean placeholder if Discord CDN is temporarily unavailable.
                pass
        threading.Thread(target=worker, daemon=True).start()

    def _home_page(self):
        self._header("Главная", "Твой центр управления и мониторинга Discord-ботов")
        content = tk.Frame(self.page_frame, bg=BG)
        self._apply_wallpaper(content, density=0.95)
        content.pack(fill="both", expand=True, padx=34, pady=(0, 30))
        top_cards = tk.Frame(content, bg=BG)
        top_cards.pack(fill="x")
        self._profile_card(top_cards)
        invite = self._card(top_cards)
        invite.pack(side="left", fill="both", expand=True, padx=(10, 0))
        inv_inner = tk.Frame(invite, bg=CARD)
        inv_inner.pack(fill="both", expand=True, padx=20, pady=18)
        tk.Label(inv_inner, text="НАШ DISCORD-СЕРВЕР", bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 8, "bold")).pack(anchor="w")
        tk.Label(inv_inner, text="Наш Discord сервер тут!", bg=CARD, fg=WHITE, font=(FONT_FAMILY, 16, "bold")).pack(anchor="w", pady=(16, 5))
        tk.Label(inv_inner, text="Новости, поддержка и общение сообщества.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(0, 14))
        tk.Button(inv_inner, text="Открыть приглашение  ↗", command=lambda: webbrowser.open(SERVER_INVITE), bg=BLUE, fg="white", relief="flat", padx=15, pady=9, cursor="hand2").pack(anchor="w")

        tk.Label(content, text="Сводка мониторинга", bg=BG, fg=WHITE, font=(FONT_FAMILY, 14, "bold")).pack(anchor="w", pady=(24, 12))
        stats = tk.Frame(content, bg=BG)
        stats.pack(fill="x")
        online = sum(1 for x in self.monitor_data.values() if x.get("online") is True)
        offline = sum(1 for x in self.monitor_data.values() if x.get("online") is False)
        no_connection = sum(1 for x in self.monitor_data.values() if x.get("error"))
        calls = sum(int(x.get("commands_called", 0) or 0) for x in self.monitor_data.values())
        active_commands = sum(int(x.get("active_commands", 0) or 0) for x in self.monitor_data.values())
        cards = [("Ботов в списке", str(len(self.config_data.get("bots", []))), BLUE_LIGHT), ("Активные боты", str(online), GREEN), ("Офлайн / нет связи", str(offline + no_connection), RED), ("Активные команды", str(active_commands), BLUE_LIGHT), ("Вызовов команд", str(calls), ORANGE)]
        for idx, (label, value, color) in enumerate(cards):
            cell = self._card(stats)
            cell.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 8, 0))
            stats.grid_columnconfigure(idx, weight=1)
            tk.Label(cell, text=label, bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8)).pack(anchor="w", padx=14, pady=(14, 7))
            tk.Label(cell, text=value, bg=CARD, fg=color, font=(FONT_FAMILY, 22, "bold")).pack(anchor="w", padx=14, pady=(0, 13))

        info = self._card(content)
        info.pack(fill="x", pady=(20, 0))
        tk.Label(info, text="Как работает мониторинг", bg=CARD, fg=WHITE, font=(FONT_FAMILY, 11, "bold")).pack(anchor="w", padx=18, pady=(14, 4))
        tk.Label(info, text="Подключи monitor_agent.py к своему discord.py-боту и добавь его /health URL и секрет. Приложение будет получать реальный статус, число серверов и счётчик команд. Без агента эти показатели не подменяются догадками.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9), wraplength=900, justify="left").pack(anchor="w", padx=18, pady=(0, 15))

    def _bots_page(self):
        self._header("Боты", "Добавляй свои проекты и следи за их состоянием")
        content = tk.Frame(self.page_frame, bg=BG)
        self._apply_wallpaper(content, density=0.95)
        content.pack(fill="both", expand=True, padx=34, pady=(0, 30))
        bar = tk.Frame(content, bg=BG)
        bar.pack(fill="x", pady=(0, 14))
        tk.Label(bar, text="Подключённые боты", bg=BG, fg=WHITE, font=(FONT_FAMILY, 14, "bold")).pack(side="left")
        tk.Button(bar, text="＋ Добавить бота", command=self.add_bot, bg=BLUE, fg="white", relief="flat", padx=16, pady=8, cursor="hand2").pack(side="right")
        bots = self.config_data.get("bots", [])
        if not bots:
            empty = self._card(content)
            empty.pack(fill="x", pady=12)
            tk.Label(empty, text="Пока нет подключённых ботов", bg=CARD, fg=WHITE, font=(FONT_FAMILY, 14, "bold")).pack(anchor="w", padx=22, pady=(25, 5))
            tk.Label(empty, text="Нажми «Добавить бота», чтобы добавить URL мониторинга.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", padx=22, pady=(0, 25))
            return
        for bot in bots:
            data = self.monitor_data.get(bot["id"], {})
            card = self._card(content)
            card.pack(fill="x", pady=6)
            row = tk.Frame(card, bg=CARD)
            row.pack(fill="x", padx=18, pady=14)
            is_online = data.get("online")
            dot_color = GREEN if is_online is True else RED if is_online is False else ORANGE
            status = "Активен" if is_online is True else "Не в сети" if is_online is False else "Нет связи" if data.get("error") else "Нет данных"
            tk.Label(row, text="●", bg=CARD, fg=dot_color, font=(FONT_FAMILY, 17)).pack(side="left", padx=(0, 12))
            info = tk.Frame(row, bg=CARD)
            info.pack(side="left", fill="x", expand=True)
            tk.Label(info, text=bot.get("name", "Discord Bot"), bg=CARD, fg=WHITE, font=(FONT_FAMILY, 12, "bold")).pack(anchor="w")
            tk.Label(info, text=f"{status}  ·  {bot.get('url', '')}", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8)).pack(anchor="w", pady=(3, 0))
            guilds = data.get("guild_count", "—")
            active = data.get("active_commands", "—")
            calls = data.get("commands_called", "—")
            for label, value in [("Серверы", guilds), ("Команды", active), ("Вызовы", calls)]:
                metric = tk.Frame(row, bg=CARD)
                metric.pack(side="left", padx=18)
                tk.Label(metric, text=label, bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8)).pack()
                tk.Label(metric, text=str(value), bg=CARD, fg=WHITE, font=(FONT_FAMILY, 13, "bold")).pack()
            tk.Button(row, text="Удалить", command=lambda item=bot: self.remove_bot(item), bg=CARD_2, fg=RED, relief="flat", padx=12, pady=7, cursor="hand2").pack(side="right", padx=(16, 0))
        tk.Button(content, text="Обновить статусы", command=self.refresh_monitors, bg=CARD_2, fg=WHITE, relief="flat", padx=14, pady=8, cursor="hand2").pack(anchor="e", pady=12)

    def _check_page(self):
        self._header("Проверка", "Анализ исходников Discord-бота и рекомендации по улучшению")
        content = tk.Frame(self.page_frame, bg=BG)
        self._apply_wallpaper(content, density=0.95)
        content.pack(fill="both", expand=True, padx=34, pady=(0, 30))
        intro = self._card(content)
        intro.pack(fill="x")
        row = tk.Frame(intro, bg=CARD)
        row.pack(fill="x", padx=18, pady=18)
        text = tk.Frame(row, bg=CARD)
        text.pack(side="left", fill="x", expand=True)
        tk.Label(text, text="Выбери файл .py или архив .zip", bg=CARD, fg=WHITE, font=(FONT_FAMILY, 13, "bold")).pack(anchor="w")
        tk.Label(text, text="Проверка ищет команды, очевидные ошибки и слабые места в исходниках.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(4, 0))
        tk.Button(row, text="Выбрать файл и проверить", command=self.run_analysis, bg=BLUE, fg="white", relief="flat", padx=16, pady=10, cursor="hand2").pack(side="right")
        self.analysis_result = tk.Frame(content, bg=BG)
        self._apply_wallpaper(self.analysis_result, density=0.7)
        self.analysis_result.pack(fill="both", expand=True, pady=(16, 0))
        if self.last_analysis:
            self._render_analysis(self.last_analysis)
        else:
            tk.Label(self.analysis_result, text="Здесь появится результат проверки.", bg=BG, fg=MUTED, font=(FONT_FAMILY, 10)).pack(anchor="w", pady=12)

    def _render_analysis(self, result):
        for child in self.analysis_result.winfo_children():
            child.destroy()
        score = result["score"]
        label, color = score_label(score)
        top = tk.Frame(self.analysis_result, bg=BG)
        top.pack(fill="x")
        score_card = self._card(top)
        score_card.pack(side="left", fill="both", expand=True, padx=(0, 8))
        tk.Label(score_card, text="ОЦЕНКА КАЧЕСТВА", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8, "bold")).pack(anchor="w", padx=18, pady=(15, 5))
        tk.Label(score_card, text=f"{score}%", bg=CARD, fg=color, font=(FONT_FAMILY, 30, "bold")).pack(anchor="w", padx=18)
        tk.Label(score_card, text=label, bg=CARD, fg=color, font=(FONT_FAMILY, 10, "bold")).pack(anchor="w", padx=18, pady=(0, 15))
        command_card = self._card(top)
        command_card.pack(side="left", fill="both", expand=True, padx=(8, 0))
        tk.Label(command_card, text="КОМАНДЫ В ИСХОДНИКАХ", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8, "bold")).pack(anchor="w", padx=18, pady=(15, 8))
        numbers = tk.Frame(command_card, bg=CARD)
        numbers.pack(fill="x", padx=18, pady=(0, 15))
        for title, value, shade in [("Найдены", result["command_count"], BLUE_LIGHT), ("Активные*", result["active_count"], GREEN), ("Помечены отключёнными", result["inactive_count"], ORANGE)]:
            cell = tk.Frame(numbers, bg=CARD)
            cell.pack(side="left", expand=True, fill="x")
            tk.Label(cell, text=str(value), bg=CARD, fg=shade, font=(FONT_FAMILY, 18, "bold")).pack(anchor="w")
            tk.Label(cell, text=title, bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8)).pack(anchor="w")
        summary = self._card(self.analysis_result)
        summary.pack(fill="x", pady=(14, 0))
        files_checked = result.get("file_count", 0)
        imports_checked = result.get("checked_imports", 0)
        findings = result.get("findings", [])
        severe = sum(1 for item in findings if item.get("severity") in ("critical", "high"))
        tk.Label(summary, text=f"Проверено файлов: {files_checked}   ·   Найдено импортов: {imports_checked}   ·   Серьёзных замечаний: {severe}", bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 9, "bold")).pack(anchor="w", padx=16, pady=12)
        tk.Label(self.analysis_result, text="Что стоит исправить", bg=BG, fg=WHITE, font=(FONT_FAMILY, 12, "bold")).pack(anchor="w", pady=(14, 6))
        issues_box = self._card(self.analysis_result)
        issues_box.pack(fill="x")
        if result.get("findings"):
            severity_names = {"critical": "КРИТИЧНО", "high": "ВАЖНО", "medium": "ПРОВЕРИТЬ", "low": "СОВЕТ"}
            issue_text = "\n".join(
                f"• [{severity_names.get(item.get('severity'), 'ЗАМЕЧАНИЕ')}] [{item.get('category', 'Анализ')}] {item.get('file', '')}: {item.get('message', '')}"
                for item in result["findings"]
            )
        else:
            issue_text = "\n".join("• " + x for x in result["issues"]) or "Критичных статических замечаний не найдено."
        tk.Label(issues_box, text=issue_text, bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9), justify="left", wraplength=930).pack(anchor="w", padx=16, pady=14)
        tk.Label(self.analysis_result, text="Рекомендации", bg=BG, fg=WHITE, font=(FONT_FAMILY, 12, "bold")).pack(anchor="w", pady=(14, 6))
        rec_box = self._card(self.analysis_result)
        rec_box.pack(fill="x")
        rec_text = "\n".join("• " + x for x in result["recommendations"]) or "Продолжай поддерживать код в актуальном состоянии."
        tk.Label(rec_box, text=rec_text, bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 9), justify="left", wraplength=930).pack(anchor="w", padx=16, pady=14)
        tk.Label(self.analysis_result, text="* Это расширенный статический анализ исходников: он проверяет синтаксис, команды, зависимости, intents, безопасность и типичные ошибки. Он не запускает бота и не может доказать, что все команды работают в реальном Discord. Активность команд означает отсутствие явного disabled или пустой заглушки.", bg=BG, fg=MUTED, font=(FONT_FAMILY, 8), wraplength=950, justify="left").pack(anchor="w", pady=(8, 0))

    def _settings_page(self):
        self._header("Настройки", "Подключение Discord-профиля и автоматических обновлений")
        content = tk.Frame(self.page_frame, bg=BG)
        self._apply_wallpaper(content, density=0.95)
        content.pack(fill="both", expand=True, padx=34, pady=(0, 30))
        oauth = self._card(content)
        oauth.pack(fill="x", pady=(0, 14))
        tk.Label(oauth, text="Discord-аккаунт", bg=CARD, fg=WHITE, font=(FONT_FAMILY, 13, "bold")).pack(anchor="w", padx=18, pady=(16, 5))
        tk.Label(oauth, text="Сессия действует только до закрытия приложения. При следующем запуске потребуется новый вход через Discord. Разрешение: identify.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9), wraplength=900, justify="left").pack(anchor="w", padx=18, pady=(0, 10))
        tk.Label(oauth, text="Application ID / Client ID (не Bot Token)", bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 9, "bold")).pack(anchor="w", padx=18, pady=(0, 5))
        self.oauth_entry = tk.Entry(oauth, bg=CARD_2, fg=WHITE, insertbackground=WHITE, relief="flat", font=(FONT_FAMILY, 10))
        self.oauth_entry.pack(fill="x", padx=18, ipady=8)
        self.oauth_entry.insert(0, self.config_data.get("oauth_client_id", ""))
        tk.Label(oauth, text=f"General Information → Application ID. В OAuth2 добавь Redirect URI: {REDIRECT_URI}", bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 8)).pack(anchor="w", padx=18, pady=8)
        tk.Button(oauth, text="Сохранить Application ID и переподключить", command=self.save_oauth_and_login, bg=BLUE, fg="white", relief="flat", padx=15, pady=9, cursor="hand2").pack(anchor="w", padx=18, pady=(0, 8))
        tk.Button(oauth, text="Выйти из Discord", command=self.logout, bg=CARD_2, fg=RED, relief="flat", padx=15, pady=8, cursor="hand2").pack(anchor="w", padx=18, pady=(0, 16))

        updates = self._card(content)
        updates.pack(fill="x", pady=(0, 14))
        tk.Label(updates, text="✦  ОБНОВЛЕНИЯ ВНУТРИ ПРИЛОЖЕНИЯ", bg=CARD, fg=WHITE, font=(FONT_FAMILY, 13, "bold")).pack(anchor="w", padx=18, pady=(16, 5))
        tk.Label(updates, text="Discord Bot Tools сам проверяет GitHub Releases, скачивает обновление в фоне и запускает тихую установку. Вручную скачивать файл и запускать его не придётся.", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9), wraplength=900, justify="left").pack(anchor="w", padx=18, pady=(0, 10))
        self.repo_entry = tk.Entry(updates, bg=CARD_2, fg=WHITE, insertbackground=WHITE, relief="flat", font=(FONT_FAMILY, 10))
        self.repo_entry.pack(fill="x", padx=18, ipady=8)
        self.repo_entry.insert(0, self.config_data.get("github_repo", ""))
        update_actions = tk.Frame(updates, bg=CARD)
        update_actions.pack(fill="x", padx=18, pady=(10, 8))
        tk.Button(update_actions, text="Сохранить репозиторий", command=self.save_settings, bg=CARD_2, fg=WHITE, relief="flat", padx=15, pady=9, cursor="hand2").pack(side="left")
        self.update_button = tk.Button(update_actions, text="Проверить и установить", command=lambda: self.check_updates(manual=True), bg=BLUE, fg="white", relief="flat", padx=15, pady=9, cursor="hand2")
        self.update_button.pack(side="left", padx=(10, 0))
        tk.Label(updates, textvariable=self.update_status_var, bg=CARD, fg=BLUE_LIGHT, font=(FONT_FAMILY, 9), wraplength=900, justify="left").pack(anchor="w", padx=18, pady=(0, 16))

        tk.Label(content, text=f"Версия приложения: {APP_VERSION}  ·  Настройки: {CONFIG_PATH}", bg=BG, fg=MUTED, font=(FONT_FAMILY, 8)).pack(anchor="w", pady=8)

    def add_bot(self):
        dialog = AddBotDialog(self)
        self.wait_window(dialog)
        if dialog.result:
            self.config_data.setdefault("bots", []).append(dialog.result)
            save_config(self.config_data)
            self.show_page("Боты")
            self.refresh_monitors()

    def remove_bot(self, item):
        if not messagebox.askyesno("Удалить бота", f"Убрать «{item.get('name')}» из списка мониторинга?"):
            return
        self.config_data["bots"] = [x for x in self.config_data.get("bots", []) if x.get("id") != item.get("id")]
        self.monitor_data.pop(item.get("id"), None)
        save_config(self.config_data)
        self.show_page("Боты")

    def refresh_monitors(self):
        if login_required(self.is_authenticated):
            return
        if self._monitor_after_id is not None:
            try:
                self.after_cancel(self._monitor_after_id)
            except Exception:
                pass
            self._monitor_after_id = None
        bots = list(self.config_data.get("bots", []))
        if not bots:
            if self.page_frame.winfo_exists():
                self._refresh_current_page()
            self._monitor_after_id = self.after(60000, self.refresh_monitors)
            return

        def worker():
            results = {}
            for bot in bots:
                secret = unprotect_secret(bot.get("secret", ""))
                try:
                    response = requests.get(bot["url"], headers={"Authorization": f"Bearer {secret}"}, timeout=6)
                    response.raise_for_status()
                    data = response.json()
                    results[bot["id"]] = {
                        "online": bool(data.get("online")),
                        "guild_count": int(data.get("guild_count", 0)),
                        "active_commands": int(data.get("active_commands", 0)),
                        "commands_called": int(data.get("commands_called", 0)),
                        "bot_name": data.get("bot_name", bot.get("name", "")),
                        "checked_at": data.get("checked_at", int(time.time())),
                    }
                except Exception as exc:
                    results[bot["id"]] = {"online": None, "error": str(exc)[:160], "checked_at": int(time.time())}
            self.after(0, lambda: self._apply_monitor_results(results))

        threading.Thread(target=worker, daemon=True).start()
        self._monitor_after_id = self.after(60000, self.refresh_monitors)

    def _apply_monitor_results(self, results):
        if login_required(self.is_authenticated):
            return
        self.monitor_data.update(results)
        self._refresh_current_page()

    def _refresh_current_page(self):
        # Rebuild the current page to update all counters without changing navigation state.
        active = next((name for name, btn in self.nav_buttons.items() if btn.cget("bg") == CARD_2), "Главная")
        self.show_page(active)

    def run_analysis(self):
        path = filedialog.askopenfilename(title="Выбери исходник Discord-бота", filetypes=[("Python и ZIP", "*.py *.zip"), ("Python", "*.py"), ("ZIP", "*.zip")])
        if not path:
            return
        try:
            result = analyze_source_path(path)
            self.last_analysis = result
            self._render_analysis(result)
        except Exception as exc:
            messagebox.showerror("Не удалось проверить файл", str(exc))

    def save_oauth_and_login(self):
        self.config_data["oauth_client_id"] = self.oauth_entry.get().strip()
        save_config(self.config_data)
        self.discord_login()

    def save_settings(self):
        repo = self.repo_entry.get().strip()
        if repo and ("/" not in repo or len(repo.split("/")) != 2):
            messagebox.showwarning("Неверный формат", "GitHub-репозиторий указывается как owner/repo.")
            return
        self.config_data["github_repo"] = repo
        save_config(self.config_data)
        self._set_update_status("Репозиторий сохранён. Запускаю проверку обновлений…")
        self.check_updates(manual=True)

    def discord_login(self):
        if self._login_in_progress:
            return
        client_id = self.config_data.get("oauth_client_id", "").strip()
        if not client_id:
            self.show_login_screen()
            messagebox.showinfo("Нужен Client ID", "Вставь Client ID на экране входа.")
            return
        self._login_in_progress = True
        if hasattr(self, "login_status_label") and self.login_status_label.winfo_exists():
            self.login_status_label.configure(text="Ожидаю подтверждение авторизации в Discord…", fg=BLUE_LIGHT)
            self.login_button.configure(state="disabled", text="Ожидание Discord…")
        threading.Thread(target=self._oauth_worker, args=(client_id,), daemon=True).start()

    def _oauth_worker(self, client_id: str):
        verifier = secrets.token_urlsafe(64)[:96]
        digest = __import__("hashlib").sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        state = secrets.token_urlsafe(24)
        result_queue: queue.Queue = queue.Queue()
        OAuthCallbackHandler.result_queue = result_queue
        server = None
        try:
            server = HTTPServer(("127.0.0.1", 8765), OAuthCallbackHandler)
            server.timeout = 1.0
            params = {
                "client_id": client_id,
                "response_type": "code",
                "redirect_uri": REDIRECT_URI,
                "scope": "identify",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "consent",
            }
            url = "https://discord.com/oauth2/authorize?" + urllib.parse.urlencode(params)
            webbrowser.open(url)

            # Keep accepting requests until the real callback arrives. Some browsers
            # request auxiliary paths first, so a single handle_request() is fragile.
            deadline = time.monotonic() + 75
            callback = None
            while time.monotonic() < deadline:
                server.handle_request()
                try:
                    callback = result_queue.get_nowait()
                    break
                except queue.Empty:
                    continue
            if callback is None:
                raise TimeoutError(
                    "Discord не вернул ответ авторизации. Если в браузере написано «нет такого приложения», "
                    "проверь Application ID: Developer Portal → твоё приложение → General Information → Application ID. "
                    "Не используй Bot Token, Public Key или ID пользователя бота. Затем проверь, что в OAuth2 добавлен "
                    f"точный Redirect URI: {REDIRECT_URI}"
                )
            if callback.get("error"):
                raise RuntimeError("Discord отклонил авторизацию: " + callback["error"])
            if not callback.get("code") or callback.get("state") != state:
                raise RuntimeError("Не удалось подтвердить ответ авторизации (state mismatch). Попробуй войти ещё раз.")
            if callback.get("iss") != "https://discord.com":
                raise RuntimeError("Не удалось подтвердить источник ответа Discord (issuer mismatch).")
            token_response = requests.post("https://discord.com/api/v10/oauth2/token", data={
                "client_id": client_id,
                "grant_type": "authorization_code",
                "code": callback["code"],
                "redirect_uri": REDIRECT_URI,
                "code_verifier": verifier,
            }, headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=15)
            if not token_response.ok:
                detail = ""
                try:
                    detail = token_response.json().get("error_description") or token_response.json().get("error") or ""
                except Exception:
                    pass
                raise RuntimeError(f"Discord не принял OAuth2-код ({token_response.status_code}). {detail}".strip())
            access_token = token_response.json()["access_token"]
            profile_response = requests.get(API_BASE + "/users/@me", headers={"Authorization": f"Bearer {access_token}"}, timeout=15)
            profile_response.raise_for_status()
            profile = profile_response.json()
            self.config_data["profile"] = {key: profile.get(key) for key in ("id", "username", "global_name", "avatar", "discriminator")}
            save_config(self.config_data)
            self.after(0, self._complete_login)
        except Exception as exc:
            def show_login_error(msg=str(exc)):
                self._login_in_progress = False
                if not self.is_authenticated:
                    self.show_login_screen()
                messagebox.showerror("Ошибка входа через Discord", msg)
                if hasattr(self, "login_status_label") and self.login_status_label.winfo_exists():
                    self.login_status_label.configure(text="Вход не выполнен. Проверь Application ID и Redirect URI.", fg=RED)
            self.after(0, show_login_error)
        finally:
            if server:
                server.server_close()

    def check_updates(self, manual: bool = False):
        if login_required(self.is_authenticated):
            return
        if self._update_check_in_progress:
            if manual:
                self._set_update_status("Проверка уже выполняется…")
            return
        repo = self.config_data.get("github_repo", "").strip()
        if not repo or not __import__("re").fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            message = "Укажи публичный GitHub-репозиторий owner/repo и сохрани настройки."
            self._set_update_status(message)
            if manual:
                messagebox.showinfo("Источник обновлений не настроен", message)
            return

        self._update_check_in_progress = True
        self._set_update_status("Проверяю наличие новой версии…")
        if hasattr(self, "update_button") and self.update_button.winfo_exists():
            self.update_button.configure(state="disabled", text="Проверяю…")

        def worker():
            try:
                response = requests.get(
                    f"https://api.github.com/repos/{repo}/releases/latest",
                    headers={"Accept": "application/vnd.github+json", "User-Agent": "Discord-Bot-Tools"},
                    timeout=15,
                )
                if response.status_code == 404:
                    self.after(0, lambda: self._finish_update_check("Пока нет опубликованных GitHub Releases."))
                    return
                response.raise_for_status()
                release = response.json()
                latest = release.get("tag_name", "")
                if not latest or not is_newer_version(latest, APP_VERSION):
                    self.after(0, lambda: self._finish_update_check(f"Установлена актуальная версия {APP_VERSION}."))
                    return
                assets = release.get("assets", [])
                asset = next((a for a in assets if a.get("name", "").lower().endswith(".exe") and "setup" in a.get("name", "").lower()), None)
                if not asset:
                    self.after(0, lambda: self._finish_update_check(f"Найдена версия {latest}, но в релизе нет DiscordBotTools-Setup.exe."))
                    return
                if sys.platform != "win32" or not getattr(sys, "frozen", False):
                    self.after(0, lambda: self._finish_update_check(f"Найдена версия {latest}. Автоустановка доступна в установленной Windows-версии приложения."))
                    return

                self.after(0, lambda: self._set_update_status(f"Скачиваю обновление {latest} внутри приложения…"))
                download = requests.get(asset["browser_download_url"], headers={"User-Agent": "Discord-Bot-Tools"}, timeout=(15, 120), stream=True)
                download.raise_for_status()
                installer_path = Path(tempfile.gettempdir()) / f"DiscordBotTools-Setup-{latest}.exe"
                digest = __import__("hashlib").sha256()
                total = int(download.headers.get("Content-Length", "0") or 0)
                received = 0
                with installer_path.open("wb") as file:
                    for chunk in download.iter_content(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        file.write(chunk)
                        digest.update(chunk)
                        received += len(chunk)
                        if total:
                            percent = min(100, int(received * 100 / total))
                            self.after(0, lambda p=percent: self._set_update_status(f"Загружаю обновление… {p}%"))
                expected_digest = str(asset.get("digest") or "")
                if expected_digest.startswith("sha256:") and digest.hexdigest().lower() != expected_digest.split(":", 1)[1].lower():
                    installer_path.unlink(missing_ok=True)
                    raise RuntimeError("Контрольная сумма установщика не совпала. Обновление отменено.")

                self.after(0, lambda: self._set_update_status(f"Обновление {latest} загружено. Устанавливаю автоматически…"))
                subprocess.Popen(
                    [str(installer_path), "/SP-", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                    close_fds=True,
                )
                self.after(0, self.destroy)
            except Exception as exc:
                message = f"Не удалось обновить приложение: {str(exc)[:180]}"
                self.after(0, lambda m=message: self._finish_update_check(m))

        threading.Thread(target=worker, daemon=True).start()

    def _set_update_status(self, message: str):
        try:
            self.update_status_var.set(message)
            self.title(f"{APP_NAME} · {message[:70]}")
        except Exception:
            pass

    def _finish_update_check(self, message: str):
        self._update_check_in_progress = False
        self._set_update_status(message)
        if hasattr(self, "update_button") and self.update_button.winfo_exists():
            self.update_button.configure(state="normal", text="Проверить и установить")
        if message.startswith("Не удалось обновить"):
            messagebox.showwarning("Обновление не установлено", message)

    def _on_close(self):
        for callback_id in (self._background_after_id, self._background_redraw_after_id, self._monitor_after_id):
            if callback_id is not None:
                try:
                    self.after_cancel(callback_id)
                except Exception:
                    pass
        self._background_after_id = None
        self._background_redraw_after_id = None
        self.destroy()


def main():
    app = DiscordBotToolsApp()
    app.mainloop()


if __name__ == "__main__":
    main()
