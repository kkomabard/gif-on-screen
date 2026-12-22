"""바탕화면 위에 투명 배경 GIF, APNG, WebP를 띄우는 작은 프로그램.

- 왼쪽 버튼으로 끌어서 위치 이동
- 오른쪽 클릭 메뉴: GIF 바꾸기 / 항상 위에 표시 / 위치 고정 / 크기 / 종료
- 위치, 설정, 고른 GIF는 settings.json 에 저장되어 다음 실행 때 그대로 복원됨

사용법: pythonw gif_on_screen.pyw [GIF/APNG/WebP 경로]
"""
import ctypes
import json
import os
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox

from PIL import Image, ImageSequence, ImageTk

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_GIF = os.path.join(HERE, "arknights-amiya-transparent.gif")
CFG_PATH = os.path.join(HERE, "settings.json")
KEY = (255, 0, 254)  # 이 색은 창에서 투명하게 처리됨
KEY_HEX = "#%02x%02x%02x" % KEY
SCALE_MIN, SCALE_MAX = 1, 500
SCALES = [50, 75, 100, 125, 150, 200, 300, 500]  # 메뉴에서 바로 고르는 크기
CACHE_BYTES = 512 * 1024 * 1024  # 크기를 바꾼 프레임을 메모리에 담아 두는 한도
TINY_PX = 24  # 이보다 작으면 우클릭하기 어려우므로 시작할 때 크기 조절 창을 띄움
DEFAULTS = {"x": None, "y": None, "topmost": True, "locked": False, "scale": 100, "gif": None}


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_cfg(cfg):
    try:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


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


class GifOnScreen:
    def __init__(self, gif_path):
        self.gif_path = gif_path
        self.cfg = load_cfg()
        self.root = tk.Tk()
        self.root.title("GIF on screen")
        self.root.overrideredirect(True)  # 테두리, 제목 표시줄 없음
        self.root.config(bg=KEY_HEX)
        self.root.attributes("-transparentcolor", KEY_HEX)

        self.label = tk.Label(self.root, bg=KEY_HEX, bd=0, highlightthickness=0, cursor="fleur")
        self.label.pack()

        self.topmost = tk.BooleanVar(value=self.cfg["topmost"])
        self.locked = tk.BooleanVar(value=self.cfg["locked"])
        self.scale = tk.IntVar(value=clamp_scale(self.cfg["scale"]) or 100)
        self.size_win = self.size_job = None
        self.apply_topmost()
        self.apply_lock()

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="GIF 바꾸기...", command=self.choose_gif)
        self.menu.add_command(label="기본 GIF로 되돌리기", command=self.reset_gif)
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
        if max(self.root.winfo_reqwidth(), self.root.winfo_reqheight()) < TINY_PX:
            self.open_size_window()

    # --- 애니메이션 ---
    def load_and_play(self):
        self.frames, self.delays = load_frames(self.gif_path)
        self.idx = 0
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
        """change()로 크기가 바뀌어도 캐릭터의 아래쪽 가운데 위치는 유지."""
        # winfo_* 는 연달아 바꿀 때 이전 값을 줄 수 있으므로 직접 기억한 위치와 이미지 크기를 씀
        cx, by = self.x + self.photo.width() // 2, self.y + self.photo.height()
        change()
        self.root.update_idletasks()
        self.move(cx - self.photo.width() // 2, by - self.photo.height())
        self.root.after(50, self.save)

    def set_gif(self, path):
        old = self.gif_path
        try:
            Image.open(path).verify()
            self.gif_path = path
            self.keep_anchor(self.load_and_play)
        except Exception as exc:
            self.gif_path = old
            self.load_and_play()
            messagebox.showerror("GIF 바꾸기", "이 파일을 열 수 없어요." + chr(10) * 2 + f"{path}" + chr(10) * 2 + f"{exc}", parent=self.root)

    def tick(self):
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

    def place_initial(self):
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        x, y = self.cfg["x"], self.cfg["y"]
        if x is None or y is None:
            x = self.root.winfo_screenwidth() - w - 40
            y = self.root.winfo_screenheight() - h - 80
        x, y = self.clamp(x, y, w, h)
        self.move(x, y)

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

    def on_release(self, e):
        self.save()

    # --- 메뉴 동작 ---
    def on_menu(self, e):
        self.size_menu.entryconfig("end", label=f"직접 조절... (현재 {self.scale.get()}%)")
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

        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x, y = win.winfo_pointerx() - w // 2, win.winfo_pointery() + 20
        vs = virtual_screen()
        if vs:
            vx, vy, vw, vh = vs
            x = min(max(x, vx), vx + vw - w - 20)
            y = min(max(y, vy), vy + vh - h - 90)
        win.geometry(f"+{x}+{y}")
        box.focus_force()
        box.selection_range(0, "end")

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
            filetypes=[("움직이는 이미지", "*.gif *.webp *.png *.apng"), ("모든 파일", "*.*")],
        )
        if path:
            self.set_gif(os.path.normpath(path))

    def reset_gif(self):
        if not os.path.isfile(DEFAULT_GIF):
            messagebox.showinfo(
                "기본 GIF로 되돌리기",
                "기본 GIF 파일이 없어요." + chr(10) * 2 + DEFAULT_GIF + chr(10) * 2 + "다른 GIF를 골라 주세요.",
                parent=self.root,
            )
            self.choose_gif()
            return
        self.set_gif(DEFAULT_GIF)

    def save(self):
        if not hasattr(self, "frames"):
            return
        self.cfg.update(
            x=self.x, y=self.y,
            topmost=self.topmost.get(), locked=self.locked.get(), scale=self.scale.get(),
            gif=None if self.gif_path == DEFAULT_GIF else self.gif_path,
        )
        save_cfg(self.cfg)

    def quit(self):
        self.save()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 고해상도 화면에서 흐려지지 않게
    except Exception:
        pass
    saved = load_cfg().get("gif")
    if len(sys.argv) > 1:
        path = os.path.abspath(sys.argv[1])
    elif saved and os.path.isfile(saved):
        path = saved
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
            filetypes=[("움직이는 이미지", "*.gif *.webp *.png *.apng"), ("모든 파일", "*.*")],
        )
        picker.destroy()
        if not path:
            sys.exit(0)
        path = os.path.normpath(path)
    GifOnScreen(path).run()
