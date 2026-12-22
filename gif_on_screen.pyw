"""바탕화면 위에 투명 배경 GIF, APNG, WebP를 띄우는 작은 프로그램.

- 왼쪽 버튼으로 끌어서 위치 이동
- 오른쪽 클릭 메뉴: 라이브러리 / GIF 바꾸기 / 기본값 / 항상 위에 표시 / 위치 고정 / 크기 / 노래 박자 / 종료
- 위치, 설정, 고른 GIF는 settings.json 에 저장되어 다음 실행 때 그대로 복원됨
- 라이브러리에 등록한 파일 목록과 기본값은 library.json 에 저장됨

사용법: pythonw gif_on_screen.pyw [GIF/APNG/WebP 경로]
"""
import bisect
import ctypes
import itertools
import json
import math
import os
import sys
import time
import tkinter as tk
from ctypes import wintypes
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageSequence, ImageTk

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_GIF = os.path.join(HERE, "arknights-amiya-transparent.gif")
CFG_PATH = os.path.join(HERE, "settings.json")
LIB_PATH = os.path.join(HERE, "library.json")
FILE_TYPES = [("움직이는 이미지", "*.gif *.webp *.png *.apng"), ("모든 파일", "*.*")]
KEY = (255, 0, 254)  # 이 색은 창에서 투명하게 처리됨
KEY_HEX = "#%02x%02x%02x" % KEY
SCALE_MIN, SCALE_MAX = 1, 500
SCALES = [50, 75, 100, 125, 150, 200, 300, 500]  # 메뉴에서 바로 고르는 크기
CACHE_BYTES = 512 * 1024 * 1024  # 크기를 바꾼 프레임을 메모리에 담아 두는 한도
TINY_PX = 24  # 이보다 작으면 우클릭하기 어려우므로 시작할 때 크기 조절 창을 띄움
DEFAULTS = {"x": None, "y": None, "topmost": True, "locked": False, "scale": 100, "gif": None, "sync": False, "sync_rate": 1.0}
SYNC_RATES = [(0.5, "절반"), (1.0, "보통"), (2.0, "두 배")]  # 박자에 맞출 때의 재생 속도


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def write_json(path, data):
    """쓰는 도중 꺼져도 기존 파일이 깨지지 않게 임시 파일에 쓴 뒤 바꿔치기함."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def save_cfg(cfg):
    write_json(CFG_PATH, cfg)


def same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class Library:
    """등록한 파일 목록과 기본값. 파일은 복사하지 않고 경로만 기억함.

    여러 개를 띄워도 서로의 변경을 덮어쓰지 않도록, 바꾸기 직전에 항상 다시 읽음.
    """

    def __init__(self):
        self.load()

    def load(self):
        self.items, self.default = [], None  # {"path", "scale"} 목록, {"path", "scale"} 또는 None
        try:
            with open(LIB_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        valid = lambda it: isinstance(it, dict) and isinstance(it.get("path"), str)
        items = data.get("items")
        self.items = [it for it in items if valid(it)] if isinstance(items, list) else []
        self.default = data["default"] if valid(data.get("default")) else None

    def write(self):
        return write_json(LIB_PATH, {"items": self.items, "default": self.default})

    def find(self, path):
        return next((it for it in self.items if same_path(it["path"], path)), None)

    def is_default(self, path):
        return self.default is not None and same_path(self.default["path"], path)

    def add(self, path, scale=None):
        self.load()
        if not self.find(path):
            self.items.append({"path": path, "scale": scale})
        return self.write()

    def remove(self, paths):
        self.load()
        self.items = [it for it in self.items if not any(same_path(it["path"], p) for p in paths)]
        if any(self.is_default(p) for p in paths):
            self.default = None
        return self.write()

    def set_default(self, path, scale):
        self.load()
        if not self.find(path):
            self.items.append({"path": path, "scale": scale})
        self.default = {"path": path, "scale": scale}
        return self.write()

    def remember_scale(self, path, scale):
        """등록한 파일이면 마지막으로 쓴 크기를 기억."""
        self.load()
        item = self.find(path)
        if item and item.get("scale") != scale:
            item["scale"] = scale
            self.write()

    def label(self, item):
        """파일 이름. 이름이 같은 파일이 있으면 폴더도 붙임."""
        name = os.path.basename(item["path"])
        if sum(os.path.basename(it["path"]).lower() == name.lower() for it in self.items) > 1:
            name += f"  ({os.path.dirname(item['path'])})"
        return name


def clamp_scale(value):
    """크기 값을 1~500 사이 정수로 맞춤. 숫자가 아니면 None."""
    try:
        return min(max(int(round(float(value))), SCALE_MIN), SCALE_MAX)
    except (TypeError, ValueError, OverflowError):
        return None


def load_frames(path):
    """GIF, APNG, WebP의 모든 프레임을 원본 크기 RGBA 이미지 목록으로 읽음."""
    frames, delays = [], []
    with Image.open(path) as src:
        # APNG의 첫 이미지가 미지원 뷰어용 대체 이미지면 애니메이션에 속하지 않으므로 건너뜀
        skip = 1 if src.info.get("default_image") and getattr(src, "n_frames", 1) > 1 else 0
        for i, fr in enumerate(ImageSequence.Iterator(src)):
            if i < skip:
                continue
            frames.append(fr.convert("RGBA"))
            delays.append(max(20, int(fr.info.get("duration", 100) or 100)))
    return frames, delays


def render_frame(rgba, scale):
    """프레임 하나를 크기에 맞추고 투명 키 색 위에 합성한 PhotoImage로 변환."""
    if scale != 100:
        w, h = rgba.size
        rgba = rgba.resize((max(1, w * scale // 100), max(1, h * scale // 100)), Image.LANCZOS)
    r, g, b, a = rgba.split()
    # 이미지 안에 키 색과 똑같은 픽셀이 있으면 구멍이 나므로 파랑 254를 253으로 살짝 바꿈
    b = b.point(lambda v: 253 if v == KEY[2] else v)
    rgb = Image.merge("RGB", (r, g, b))
    mask = a.point(lambda v: 255 if v >= 128 else 0)
    canvas = Image.new("RGB", rgb.size, KEY)
    canvas.paste(rgb, (0, 0), mask)
    return ImageTk.PhotoImage(canvas)


def virtual_screen():
    """여러 모니터를 합친 전체 화면 영역 (x, y, w, h)."""
    try:
        gsm = ctypes.windll.user32.GetSystemMetrics
        return gsm(76), gsm(77), gsm(78), gsm(79)
    except Exception:
        return None


class MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def monitor_area(x, y, w, h):
    """주어진 영역이 가장 많이 걸친(없으면 가장 가까운) 모니터 영역 (x, y, w, h)."""
    try:
        user32 = ctypes.windll.user32
        user32.MonitorFromRect.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        rect = wintypes.RECT(x, y, x + w, y + h)
        info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
        monitor = user32.MonitorFromRect(ctypes.byref(rect), 2)  # 2: 겹치는 모니터가 없으면 가장 가까운 것
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        m = info.rcMonitor
        return m.left, m.top, m.right - m.left, m.bottom - m.top
    except Exception:
        return None


def fit_axis(pos, size, start, length):
    """한 방향의 위치를 화면 안으로 맞춤. 화면보다 크면 화면에 빈 곳이 남지 않게만 맞춤."""
    a, b = start, start + length - size
    return min(max(pos, min(a, b)), max(a, b))


class GifOnScreen:
    def __init__(self, gif_path, scale=None):
        self.gif_path = gif_path
        self.cfg = load_cfg()
        self.lib = Library()
        self.lib_win, self.lib_rows = None, {}
        self.root = tk.Tk()
        self.root.title("GIF on screen")
        self.root.overrideredirect(True)  # 테두리, 제목 표시줄 없음
        self.root.config(bg=KEY_HEX)
        self.root.attributes("-transparentcolor", KEY_HEX)

        self.label = tk.Label(self.root, bg=KEY_HEX, bd=0, highlightthickness=0, cursor="fleur")
        self.label.pack()

        self.topmost = tk.BooleanVar(value=self.cfg["topmost"])
        self.locked = tk.BooleanVar(value=self.cfg["locked"])
        self.scale = tk.IntVar(value=clamp_scale(scale) or clamp_scale(self.cfg["scale"]) or 100)
        self.size_win = self.size_job = None
        self.sync = tk.BooleanVar(value=bool(self.cfg["sync"]))
        rate = self.cfg["sync_rate"]
        self.sync_rate = tk.DoubleVar(value=rate if rate in [r for r, _ in SYNC_RATES] else 1.0)
        self.tracker = self.motion = None
        self.apply_topmost()
        self.apply_lock()

        self.menu = tk.Menu(self.root, tearoff=0)
        self.lib_menu = tk.Menu(self.menu, tearoff=0)  # 내용은 메뉴를 열 때마다 채움
        self.lib_current = tk.StringVar()
        self.menu.add_cascade(label="라이브러리", menu=self.lib_menu)
        self.menu.add_command(label="GIF 바꾸기...", command=self.choose_gif)
        self.menu.add_separator()
        self.menu.add_command(label="지금 GIF와 크기를 기본값으로 지정", command=self.set_default)
        self.menu.add_command(label="기본값으로 되돌리기", command=self.reset_gif)
        self.menu.add_separator()
        self.menu.add_checkbutton(label="항상 위에 표시", variable=self.topmost, command=self.apply_topmost)
        self.menu.add_checkbutton(label="위치 고정", variable=self.locked, command=self.apply_lock)
        size_menu = tk.Menu(self.menu, tearoff=0)
        for s in SCALES:
            size_menu.add_radiobutton(label=f"{s}%", value=s, variable=self.scale, command=self.apply_scale)
        size_menu.add_separator()
        size_menu.add_command(label="직접 조절...", command=self.open_size_window)
        self.size_menu = size_menu
        self.menu.add_cascade(label="크기", menu=size_menu)
        self.menu.add_separator()
        self.menu.add_checkbutton(variable=self.sync, command=self.apply_sync)  # 이름은 메뉴를 열 때마다 채움
        self.sync_index = self.menu.index("end")
        self.sync_menu = tk.Menu(self.menu, tearoff=0)
        for rate, text in SYNC_RATES:
            self.sync_menu.add_radiobutton(label=text, value=rate, variable=self.sync_rate, command=self.save)
        self.menu.add_cascade(label="박자 속도", menu=self.sync_menu)
        self.menu.add_separator()
        self.menu.add_command(label="종료", command=self.quit)

        for w in (self.root, self.label):
            w.bind("<ButtonPress-1>", self.on_press)
            w.bind("<B1-Motion>", self.on_drag)
            w.bind("<ButtonRelease-1>", self.on_release)
            w.bind("<Button-3>", self.on_menu)
        self.root.bind("<Escape>", lambda e: self.quit())

        self.frames, self.delays, self.idx, self.job = [], [], 0, None
        self.cache, self.cache_used = {}, 0
        self.load_and_play()
        self.place_initial()
        if self.sync.get():
            self.apply_sync()
        if max(self.root.winfo_reqwidth(), self.root.winfo_reqheight()) < TINY_PX:
            self.open_size_window()

    # --- 애니메이션 ---
    def load_and_play(self):
        self.frames, self.delays = load_frames(self.gif_path)
        self.idx = 0
        self.measure_loop()
        self.restart()

    def restart(self):
        """만들어 둔 프레임을 버리고 현재 크기로 다시 재생."""
        if self.job:
            self.root.after_cancel(self.job)
        self.cache, self.cache_used = {}, 0
        # 슬라이더를 끄는 중에는 self.scale 이 먼저 바뀌므로, 재생에 쓰는 크기는 따로 둠
        self.play_scale = self.scale.get()
        self.tick()

    def keep_anchor(self, change):
        """change()로 크기가 바뀌어도 캐릭터의 아래쪽 가운데 위치는 유지하되, 화면 밖으로는 나가지 않게 함."""
        # winfo_* 는 연달아 바꿀 때 이전 값을 줄 수 있으므로 직접 기억한 위치와 이미지 크기를 씀
        area = monitor_area(self.x, self.y, self.photo.width(), self.photo.height())
        change()
        self.root.update_idletasks()
        w, h = self.photo.width(), self.photo.height()
        cx, by = self.anchor
        x, y = cx - w // 2, by - h
        if area:
            x, y = fit_axis(x, w, area[0], area[2]), fit_axis(y, h, area[1], area[3])
        self.move(x, y)
        self.root.after(50, self.save)

    def set_gif(self, path, scale=None):
        """다른 파일로 바꿈. scale 을 주면 크기도 함께 바꿈."""
        try:
            frames, delays = load_frames(path)  # 다 읽은 뒤에 바꿔서, 실패해도 지금 GIF는 그대로 둠
        except Exception as exc:
            messagebox.showerror("GIF 바꾸기", "이 파일을 열 수 없어요." + chr(10) * 2 + f"{path}" + chr(10) * 2 + f"{exc}", parent=self.root)
            return
        self.save()  # 지금 GIF의 크기를 라이브러리에 남겨 둠
        self.gif_path, self.frames, self.delays, self.idx = path, frames, delays, 0
        self.measure_loop()
        self.scale.set(clamp_scale(scale) or self.scale.get())
        self.apply_scale()
        self.refresh_library_window()

    def tick(self):
        if self.tracker and len(self.frames) > 1:
            self.tick_synced()
            return
        started = time.perf_counter()
        photo = self.get_photo(self.idx)
        self.label.config(image=photo)
        self.photo = photo  # 참조를 놓으면 화면에서 이미지가 사라짐
        # 프레임을 만드는 데 쓴 시간만큼 덜 기다리고, 늦었으면 프레임을 건너뛰어 재생 속도를 유지
        wait = self.delays[self.idx] - int((time.perf_counter() - started) * 1000)
        self.idx = (self.idx + 1) % len(self.frames)
        while wait <= 0:
            wait += self.delays[self.idx]
            self.idx = (self.idx + 1) % len(self.frames)
        self.job = self.root.after(max(10, wait), self.tick)  # 화면을 다시 그릴 틈은 항상 남김

    # --- 노래 박자 ---
    def measure_loop(self):
        """프레임이 바뀔 때마다 박자 맞추기에 쓸 값을 다시 계산."""
        self.ends = list(itertools.accumulate(self.delays))  # 각 프레임이 끝나는 시각(ms)
        self.pos, self.pos_at = 0.0, time.perf_counter()  # 한 바퀴 중 어디인지(0~1)와 그때의 시각
        self.motion = None
        if self.tracker and len(self.frames) > 1:
            from beat_sync import LoopMotion
            self.motion = LoopMotion(self.frames, self.delays)

    def apply_sync(self):
        if self.sync.get() and not self.tracker:
            try:
                from beat_sync import BeatTracker
            except ImportError as exc:
                self.sync.set(False)
                messagebox.showerror(
                    "노래 박자", "필요한 패키지가 없어요. 아래 명령으로 설치해 주세요." + chr(10) * 2
                    + "pip install numpy pyaudiowpatch" + chr(10) * 2 + f"{exc}", parent=self.root,
                )
                return
            self.tracker = BeatTracker()
            self.measure_loop()
            self.pos = (self.ends[self.idx] - self.delays[self.idx]) / self.ends[-1]  # 보던 곳부터 이어서
        elif not self.sync.get() and self.tracker:
            self.tracker.stop()
            self.tracker = None
        self.save()

    def sync_status(self):
        if not self.tracker:
            return "꺼짐"
        beat = self.tracker.beat
        if beat:
            return f"약 {beat[0]:.0f} BPM"
        return {"silent": "소리 없음", "error": "소리를 들을 수 없음"}.get(self.tracker.state, "박자 찾는 중...")

    def tick_synced(self):
        """박자를 찾았으면 노래에 맞춰, 아니면 원래 속도로 재생."""
        now = time.perf_counter()
        dt, self.pos_at = now - self.pos_at, now
        total, beat = self.ends[-1], self.tracker.beat
        speed = 1000 / total  # 1초에 몇 바퀴 도는지
        step = dt * speed
        if beat:
            bpm, beat_at = beat
            beats = self.motion.beats_per_loop(bpm)
            speed = bpm / 60 / beats * self.sync_rate.get()
            step = dt * speed
            # 어긋난 만큼 조금씩 따라감. 되감기면 어색하므로 뒤로는 가지 않음
            unit = self.sync_rate.get() / beats  # 한 박 동안 움직이는 거리
            target = (now - beat_at) * speed + self.motion.offset(beats)
            error = (target - self.pos - step + unit / 2) % unit - unit / 2
            step = max(0.0, step + error * (1 - math.exp(-dt / 0.4)))
        self.pos = (self.pos + step) % 1.0
        self.idx = min(bisect.bisect_right(self.ends, self.pos * total), len(self.frames) - 1)
        photo = self.get_photo(self.idx)
        self.label.config(image=photo)
        self.photo = photo
        left = (self.ends[self.idx] / total - self.pos) / speed - (time.perf_counter() - now)
        self.job = self.root.after(min(max(10, math.ceil(left * 1000)), 200), self.tick)

    def get_photo(self, idx):
        """프레임은 처음 보일 때 만들고, 한도 안에서만 담아 둠."""
        photo = self.cache.get(idx)
        if photo is None:
            photo = render_frame(self.frames[idx], self.play_scale)
            size = photo.width() * photo.height() * 4
            if self.cache_used + size <= CACHE_BYTES:
                self.cache[idx] = photo
                self.cache_used += size
        return photo

    # --- 위치 ---
    def move(self, x, y):
        self.x, self.y = x, y
        self.root.geometry(f"+{x}+{y}")

    def set_anchor(self):
        """지금 위치를 크기를 바꿀 때의 기준점(아래쪽 가운데)으로 기억.

        화면 안으로 밀어 넣은 위치는 기준으로 삼지 않아서, 크기를 되돌리면 제자리로 돌아옴.
        """
        self.anchor = self.x + self.photo.width() // 2, self.y + self.photo.height()

    def place_initial(self):
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        x, y = self.cfg["x"], self.cfg["y"]
        if x is None or y is None:
            x = self.root.winfo_screenwidth() - w - 40
            y = self.root.winfo_screenheight() - h - 80
        x, y = self.clamp(x, y, w, h)
        self.move(x, y)
        self.set_anchor()

    def clamp(self, x, y, w, h):
        vs = virtual_screen()
        if not vs:
            return x, y
        vx, vy, vw, vh = vs
        x = min(max(x, vx - w // 2), vx + vw - w // 2)
        y = min(max(y, vy), vy + vh - h // 2)
        return x, y

    def on_press(self, e):
        self.drag_off = (e.x_root - self.x, e.y_root - self.y)

    def on_drag(self, e):
        if self.locked.get():
            return
        dx, dy = self.drag_off
        self.move(e.x_root - dx, e.y_root - dy)
        self.set_anchor()

    def on_release(self, e):
        self.save()

    # --- 메뉴 동작 ---
    def on_menu(self, e):
        self.fill_library_menu()
        self.size_menu.entryconfig("end", label=f"직접 조절... (현재 {self.scale.get()}%)")
        status = f" - {self.sync_status()}" if self.tracker else ""
        self.menu.entryconfig(self.sync_index, label="노래 박자에 맞추기" + status)
        self.menu.entryconfig(self.sync_index + 1, state="normal" if self.tracker else "disabled")
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def apply_topmost(self):
        self.root.attributes("-topmost", self.topmost.get())
        self.save()

    def apply_lock(self):
        self.label.config(cursor="arrow" if self.locked.get() else "fleur")
        self.save()

    def apply_scale(self):
        if self.size_job:
            self.root.after_cancel(self.size_job)
            self.size_job = None
        self.keep_anchor(self.restart)
        if self.size_win:
            self.size_text.set(str(self.scale.get()))

    def open_size_window(self):
        """1~500% 사이를 슬라이더나 숫자로 정하는 창."""
        if self.size_win:
            self.size_win.lift()
            self.size_win.focus_force()
            return
        win = self.size_win = tk.Toplevel(self.root)
        win.title("크기 조절")
        win.resizable(False, False)
        win.transient(self.root)  # 크게 키운 GIF에 가려지지 않게 항상 그 위에 둠
        win.attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self.close_size_window)
        win.bind("<Escape>", lambda e: self.close_size_window())

        self.size_text = tk.StringVar(value=str(self.scale.get()))
        # 슬라이더는 self.scale 을 직접 바꾸므로 메뉴와도 항상 같은 값을 가리킴
        tk.Scale(
            win, from_=SCALE_MIN, to=SCALE_MAX, orient="horizontal", length=360, showvalue=False,
            variable=self.scale, command=self.on_size_slide,
        ).pack(side="left", padx=(12, 6), pady=12)
        box = tk.Spinbox(
            win, from_=SCALE_MIN, to=SCALE_MAX, width=5, justify="right",
            textvariable=self.size_text, command=self.on_size_entry,
        )
        box.pack(side="left")
        box.bind("<Return>", self.on_size_entry)
        box.bind("<FocusOut>", self.on_size_entry)
        tk.Label(win, text="%").pack(side="left", padx=(2, 12))

        self.place_near_pointer(win)
        box.focus_force()
        box.selection_range(0, "end")

    def place_near_pointer(self, win):
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x, y = win.winfo_pointerx() - w // 2, win.winfo_pointery() + 20
        vs = virtual_screen()
        if vs:
            vx, vy, vw, vh = vs
            x = min(max(x, vx), vx + vw - w - 20)
            y = min(max(y, vy), vy + vh - h - 90)
        win.geometry(f"+{x}+{y}")

    def on_size_slide(self, value):
        if self.size_text.get() == str(self.scale.get()):
            return
        self.size_text.set(str(self.scale.get()))
        # 끄는 동안 너무 자주 다시 그리지 않게 묶어서 적용
        if not self.size_job:
            self.size_job = self.root.after(40, self.apply_scale)

    def on_size_entry(self, e=None):
        value = clamp_scale(self.size_text.get())
        if value is None or value == self.scale.get():
            self.size_text.set(str(self.scale.get()))
            return
        self.scale.set(value)
        self.apply_scale()

    def close_size_window(self):
        win = self.size_win
        self.on_size_entry()  # 입력만 하고 닫아도 적용
        self.size_win = None
        win.destroy()

    def choose_gif(self):
        start = os.path.dirname(self.gif_path) if os.path.isfile(self.gif_path) else HERE
        path = filedialog.askopenfilename(
            parent=self.root,
            title="띄울 GIF 고르기",
            initialdir=start,
            filetypes=FILE_TYPES,
        )
        if path:
            path = os.path.normpath(path)
            self.lib.load()
            self.set_gif(path, (self.lib.find(path) or {}).get("scale"))

    # --- 기본값 ---
    def set_default(self):
        self.check_saved(self.lib.set_default(self.gif_path, self.scale.get()))

    def reset_gif(self):
        self.lib.load()
        default = self.lib.default or {"path": DEFAULT_GIF, "scale": None}
        if not os.path.isfile(default["path"]):
            messagebox.showinfo(
                "기본값으로 되돌리기",
                "기본값으로 쓸 파일이 없어요." + chr(10) * 2 + default["path"] + chr(10) * 2 + "다른 GIF를 골라 주세요.",
                parent=self.root,
            )
            self.choose_gif()
            return
        self.set_gif(default["path"], default.get("scale"))

    # --- 라이브러리 ---
    def check_saved(self, ok):
        """라이브러리를 바꾼 뒤 화면을 맞추고, 저장하지 못했으면 알림."""
        self.refresh_library_window()
        if not ok:
            messagebox.showerror("라이브러리", "저장하지 못했어요." + chr(10) * 2 + LIB_PATH, parent=self.lib_win or self.root)

    def fill_library_menu(self):
        self.lib.load()
        menu = self.lib_menu
        menu.delete(0, "end")
        current = self.lib.find(self.gif_path)
        self.lib_current.set(current["path"] if current else "")
        for item in self.lib.items:
            path = item["path"]
            menu.add_radiobutton(
                label=self.lib.label(item) + ("  ★ 기본값" if self.lib.is_default(path) else ""),
                value=path, variable=self.lib_current,
                command=lambda it=item: self.set_gif(it["path"], it.get("scale")),
                state="normal" if os.path.isfile(path) else "disabled",
            )
        if not self.lib.items:
            menu.add_command(label="(등록한 파일 없음)", state="disabled")
        menu.add_separator()
        menu.add_command(
            label="지금 GIF 등록", state="disabled" if current else "normal",
            command=lambda: self.check_saved(self.lib.add(self.gif_path, self.scale.get())),
        )
        menu.add_command(label="파일 등록...", command=self.add_files)
        menu.add_command(label="라이브러리 관리...", command=self.open_library_window)

    def add_files(self):
        parent = self.lib_win or self.root
        paths = filedialog.askopenfilenames(
            parent=parent,
            title="라이브러리에 등록할 파일 고르기 (여러 개 선택 가능)",
            initialdir=os.path.dirname(self.gif_path),
            filetypes=FILE_TYPES,
        )
        failed, saved = [], True
        for path in map(os.path.normpath, paths):
            try:
                with Image.open(path) as img:
                    img.verify()
            except Exception:
                failed.append(path)
                continue
            saved = self.lib.add(path) and saved
        if paths:
            self.check_saved(saved)
        if failed:
            messagebox.showerror("파일 등록", "이 파일은 열 수 없어서 등록하지 않았어요." + chr(10) * 2 + chr(10).join(failed), parent=parent)

    def open_library_window(self):
        if self.lib_win:
            self.lib_win.lift()
            self.lib_win.focus_force()
            return
        win = self.lib_win = tk.Toplevel(self.root)
        win.title("라이브러리 관리")
        win.transient(self.root)
        win.attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self.close_library_window)
        win.bind("<Escape>", lambda e: self.close_library_window())

        buttons = tk.Frame(win)
        buttons.pack(side="bottom", fill="x", padx=12, pady=(0, 12))
        for text, command in (
            ("띄우기", self.show_selected),
            ("기본값으로 지정", self.default_selected),
            ("목록에서 빼기", self.remove_selected),
        ):
            ttk.Button(buttons, text=text, command=command).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="파일 등록...", command=self.add_files).pack(side="right")

        body = tk.Frame(win)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        tree = self.lib_tree = ttk.Treeview(body, columns=("state", "folder"), height=10)
        for col, text, width in (("#0", "파일", 240), ("state", "상태", 120), ("folder", "폴더", 320)):
            tree.heading(col, text=text, anchor="w")
            tree.column(col, width=width)
        bar = ttk.Scrollbar(body, command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        tree.bind("<Double-1>", lambda e: self.show_selected() if tree.identify_row(e.y) else None)
        tree.bind("<Return>", lambda e: self.show_selected())
        tree.bind("<Delete>", lambda e: self.remove_selected())

        self.refresh_library_window()
        self.place_near_pointer(win)
        tree.focus_force()

    def refresh_library_window(self):
        if not self.lib_win:
            return
        self.lib.load()
        tree = self.lib_tree
        selected = {self.lib_rows[row]["path"] for row in tree.selection()}
        tree.delete(*tree.get_children())
        self.lib_rows = {}
        for item in self.lib.items:
            path = item["path"]
            state = []
            if self.lib.is_default(path):
                state.append("★ 기본값")
            if same_path(path, self.gif_path):
                state.append("표시 중")
            if not os.path.isfile(path):
                state.append("파일 없음")
            row = tree.insert("", "end", text=os.path.basename(path), values=(", ".join(state), os.path.dirname(path)))
            self.lib_rows[row] = item
            if path in selected:
                tree.selection_add(row)

    def selected_items(self):
        return [self.lib_rows[row] for row in self.lib_tree.selection()]

    def show_selected(self):
        items = self.selected_items()
        if items:
            path = items[0]["path"]
            self.lib.load()  # 창을 연 뒤에 크기를 바꿨을 수 있음
            self.set_gif(path, (self.lib.find(path) or {}).get("scale"))

    def default_selected(self):
        items = self.selected_items()
        if items:
            path = items[0]["path"]
            self.lib.load()
            scale = self.scale.get() if same_path(path, self.gif_path) else (self.lib.find(path) or {}).get("scale")
            self.check_saved(self.lib.set_default(path, scale))

    def remove_selected(self):
        """목록에서만 빼고 파일은 지우지 않음."""
        items = self.selected_items()
        if items:
            self.check_saved(self.lib.remove([it["path"] for it in items]))

    def close_library_window(self):
        win, self.lib_win = self.lib_win, None
        win.destroy()

    def save(self):
        if not hasattr(self, "frames"):
            return
        self.cfg.update(
            x=self.x, y=self.y,
            topmost=self.topmost.get(), locked=self.locked.get(), scale=self.scale.get(),
            sync=self.sync.get(), sync_rate=self.sync_rate.get(),
            gif=None if self.gif_path == DEFAULT_GIF else self.gif_path,
        )
        save_cfg(self.cfg)
        self.lib.remember_scale(self.gif_path, self.scale.get())

    def quit(self):
        self.save()
        if self.tracker:
            self.tracker.stop()
            self.tracker.thread.join(2)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 고해상도 화면에서 흐려지지 않게
    except Exception:
        pass
    saved = load_cfg().get("gif")
    library = Library()
    scale = None  # None 이면 마지막으로 쓴 크기
    if len(sys.argv) > 1:
        path = os.path.abspath(sys.argv[1])
        scale = (library.find(path) or {}).get("scale")
    elif saved and os.path.isfile(saved):
        path = saved
    elif saved and library.default and os.path.isfile(library.default["path"]):
        # 마지막에 띄운 파일이 없어졌으면 기본값으로
        path, scale = library.default["path"], library.default.get("scale")
    else:
        path = DEFAULT_GIF
    if not os.path.isfile(path):
        # 띄울 GIF가 없으면 처음 한 번 파일을 고르게 함
        picker = tk.Tk()
        picker.withdraw()
        path = filedialog.askopenfilename(
            parent=picker,
            title="띄울 GIF 고르기",
            initialdir=HERE,
            filetypes=FILE_TYPES,
        )
        picker.destroy()
        if not path:
            sys.exit(0)
        path = os.path.normpath(path)
    GifOnScreen(path, scale).run()
