"""바탕화면 위에 투명 배경 GIF를 띄우는 작은 프로그램.

- 왼쪽 버튼으로 끌어서 위치 이동
- 오른쪽 클릭 메뉴: GIF 바꾸기 / 항상 위에 표시 / 위치 고정 / 크기 / 종료
- 위치, 설정, 고른 GIF는 settings.json 에 저장되어 다음 실행 때 그대로 복원됨

사용법: pythonw gif_on_screen.pyw [GIF 경로]
"""
import ctypes
import json
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox

from PIL import Image, ImageSequence, ImageTk

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_GIF = os.path.join(HERE, "arknights-amiya-transparent.gif")
CFG_PATH = os.path.join(HERE, "settings.json")
KEY = (255, 0, 254)  # 이 색은 창에서 투명하게 처리됨
KEY_HEX = "#%02x%02x%02x" % KEY
SCALES = [50, 75, 100, 125, 150, 200]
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


def load_frames(path, scale):
    """GIF의 모든 프레임을 투명 키 색 위에 합성한 PhotoImage 목록으로 변환."""
    src = Image.open(path)
    frames, delays = [], []
    for fr in ImageSequence.Iterator(src):
        rgba = fr.convert("RGBA")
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
        frames.append(ImageTk.PhotoImage(canvas))
        delays.append(max(20, int(fr.info.get("duration", 100) or 100)))
    return frames, delays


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
        self.scale = tk.IntVar(value=self.cfg["scale"] if self.cfg["scale"] in SCALES else 100)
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
        self.load_and_play()
        self.place_initial()

    # --- 애니메이션 ---
    def load_and_play(self):
        if self.job:
            self.root.after_cancel(self.job)
        self.frames, self.delays = load_frames(self.gif_path, self.scale.get())
        self.idx = 0
        self.tick()

    def reload_keep_anchor(self):
        """다시 불러와도 캐릭터의 아래쪽 가운데 위치는 유지."""
        old_w, old_h = self.root.winfo_width(), self.root.winfo_height()
        cx, by = self.root.winfo_x() + old_w // 2, self.root.winfo_y() + old_h
        self.load_and_play()
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        self.root.geometry(f"+{cx - w // 2}+{by - h}")
        self.root.after(50, self.save)

    def set_gif(self, path):
        old = self.gif_path
        try:
            Image.open(path).verify()
            self.gif_path = path
            self.reload_keep_anchor()
        except Exception as exc:
            self.gif_path = old
            self.load_and_play()
            messagebox.showerror("GIF 바꾸기", "이 파일을 열 수 없어요." + chr(10) * 2 + f"{path}" + chr(10) * 2 + f"{exc}", parent=self.root)

    def tick(self):
        self.label.config(image=self.frames[self.idx])
        delay = self.delays[self.idx]
        self.idx = (self.idx + 1) % len(self.frames)
        self.job = self.root.after(delay, self.tick)

    # --- 위치 ---
    def place_initial(self):
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        x, y = self.cfg["x"], self.cfg["y"]
        if x is None or y is None:
            x = self.root.winfo_screenwidth() - w - 40
            y = self.root.winfo_screenheight() - h - 80
        x, y = self.clamp(x, y, w, h)
        self.root.geometry(f"+{x}+{y}")

    def clamp(self, x, y, w, h):
        vs = virtual_screen()
        if not vs:
            return x, y
        vx, vy, vw, vh = vs
        x = min(max(x, vx - w // 2), vx + vw - w // 2)
        y = min(max(y, vy), vy + vh - h // 2)
        return x, y

    def on_press(self, e):
        self.drag_off = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def on_drag(self, e):
        if self.locked.get():
            return
        dx, dy = self.drag_off
        self.root.geometry(f"+{e.x_root - dx}+{e.y_root - dy}")

    def on_release(self, e):
        self.save()

    # --- 메뉴 동작 ---
    def on_menu(self, e):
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
        self.reload_keep_anchor()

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
            x=self.root.winfo_x(), y=self.root.winfo_y(),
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
