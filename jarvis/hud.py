"""The floating HUD (an animated arc-reactor ring with what Jarvis heard and said) and the
system-tray icon. Tkinter must run on the main thread; other threads call the public
methods, which queue work for the UI thread."""
from __future__ import annotations

import ctypes
import math
import os
import queue
import time
import tkinter as tk

BG = "#070c11"
PANEL = "#0b141c"
CYAN = "#19d3ff"
CYAN_DIM = "#0d5a70"
TEXT = "#d6f3ff"
MUTED = "#6c8a99"
AMBER = "#ffb52e"
RED = "#ff5c5c"
GREEN = "#3ddc84"
FONT = "Segoe UI"

STATE_LOOK = {  # state -> (color, label)
    "loading": (MUTED, "Starting up"),
    "idle": (CYAN, "Say “Hey Jarvis”"),
    "listening": (CYAN, "Listening"),
    "transcribing": (CYAN, "Got it"),
    "thinking": (AMBER, "Thinking"),
    "working": (AMBER, "Working"),
    "speaking": (CYAN, "Speaking"),
    "confirm": (AMBER, "Waiting for your OK"),
    "muted": (MUTED, "Mic muted"),
    "error": (RED, "Problem"),
}
RING = 104


class HUD:
    def __init__(self, settings, on_text, on_listen, on_stop, on_quit, get_level, on_mute,
                 on_phone=None):
        self.s = settings
        self.on_phone = on_phone or (lambda: None)
        self.on_text, self.on_listen, self.on_stop = on_text, on_listen, on_stop
        self.on_quit, self.get_level, self.on_mute = on_quit, get_level, on_mute
        self.state = "loading"
        self.muted = False
        self._q: queue.Queue = queue.Queue()
        self._confirm_cb = None
        self._t0 = time.time()
        self._build()
        self._tray = None

    # ---------- thread-safe API ----------
    def post(self, fn, *args):
        self._q.put((fn, args))

    def set_state(self, state: str):
        self.post(self._set_state, state)

    def show_user(self, text: str):
        self.post(self._set_text, self.heard, f"“{text}”" if text else "")

    def show_reply(self, text: str):
        self.post(self._set_text, self.reply, text)

    def set_status(self, text: str):
        self.post(self._set_text, self.status, text)

    def ask_confirm(self, question: str, detail: str, callback):
        self.post(self._show_confirm, question, detail, callback)

    def hide_confirm(self):
        self.post(self._hide_confirm)

    def notify(self, title: str, message: str):
        try:
            from winotify import Notification, audio

            n = Notification(app_id=self.s.assistant_name, title=title, msg=message, duration="long")
            n.set_audio(audio.Reminder, loop=False)
            n.show()
        except Exception:
            pass

    # ---------- building ----------
    def _build(self):
        try:  # sharp text on high-DPI screens
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        r = self.root = tk.Tk()
        r.title("Jarvis HUD")
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        r.attributes("-alpha", 0.95)
        r.configure(bg=CYAN_DIM)
        scale = r.winfo_fpixels("1i") / 96
        self.k = scale
        px = lambda v: int(v * scale)  # noqa: E731
        self.W = px(430)  # fixed width; height follows the content
        self._h = 0

        outer = tk.Frame(r, bg=PANEL, padx=px(12), pady=px(10))
        outer.pack(padx=1, pady=1, fill="both", expand=True)
        top = tk.Frame(outer, bg=PANEL)
        top.pack(fill="x")
        self.canvas = tk.Canvas(top, width=px(RING), height=px(RING), bg=PANEL, highlightthickness=0)
        self.canvas.pack(side="left")
        right = tk.Frame(top, bg=PANEL)
        right.pack(side="left", fill="both", expand=True, padx=(px(12), 0))
        head = tk.Frame(right, bg=PANEL)
        head.pack(fill="x")
        tk.Label(head, text="J.A.R.V.I.S", fg=CYAN, bg=PANEL, font=(FONT, 9, "bold")).pack(side="left")
        close = tk.Label(head, text="✕", fg=MUTED, bg=PANEL, font=(FONT, 9), cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self._hide())
        self.state_lbl = tk.Label(right, text="", fg=TEXT, bg=PANEL, font=(FONT, 13, "bold"), anchor="w")
        self.state_lbl.pack(fill="x")
        wrap = self.W - px(RING) - px(44)
        self.heard = tk.Label(right, text="", fg=MUTED, bg=PANEL, font=(FONT, 9, "italic"),
                              anchor="w", justify="left", wraplength=wrap)
        self.heard.pack(fill="x")
        self.reply = tk.Label(outer, text="", fg=TEXT, bg=PANEL, font=(FONT, 10), anchor="w",
                              justify="left", wraplength=self.W - px(30))
        self.reply.pack(fill="x", pady=(px(6), 0))
        self.status = tk.Label(outer, text="", fg=MUTED, bg=PANEL, font=(FONT, 8), anchor="w",
                               justify="left", wraplength=self.W - px(30))
        self.status.pack(fill="x", pady=(px(4), 0))
        self.reply.pack_forget()  # shown once there's a reply

        # confirmation box (hidden until a risky action needs a yes)
        self.confirm = tk.Frame(outer, bg="#1a1408", padx=px(8), pady=px(6),
                                highlightbackground=AMBER, highlightthickness=1)
        self.c_q = tk.Label(self.confirm, text="", fg=AMBER, bg="#1a1408", font=(FONT, 10, "bold"),
                            anchor="w", justify="left", wraplength=self.W - px(50))
        self.c_q.pack(fill="x")
        self.c_d = tk.Label(self.confirm, text="", fg=TEXT, bg="#1a1408", font=("Consolas", 8),
                            anchor="w", justify="left", wraplength=self.W - px(50))
        self.c_d.pack(fill="x", pady=(px(2), px(4)))
        btns = self.c_btns = tk.Frame(self.confirm, bg="#1a1408")
        btns.pack(fill="x")
        for label, val, color in (("Yes", True, GREEN), ("No", False, RED)):
            b = tk.Label(btns, text=f"  {label}  ", fg=BG, bg=color, font=(FONT, 9, "bold"), cursor="hand2")
            b.pack(side="left", padx=(0, px(8)))
            b.bind("<Button-1>", lambda e, v=val: self._answer(v))
        tk.Label(btns, text="or say yes / no", fg=MUTED, bg="#1a1408", font=(FONT, 8)).pack(side="left")

        # typing box
        self.entry_var = tk.StringVar()
        self.entry = tk.Entry(outer, textvariable=self.entry_var, bg=BG, fg=TEXT, insertbackground=CYAN,
                              relief="flat", font=(FONT, 10), highlightthickness=1,
                              highlightbackground=CYAN_DIM, highlightcolor=CYAN)
        self.entry.pack(fill="x", pady=(px(8), 0), ipady=px(4))
        self._placeholder(True)
        self.entry.bind("<FocusIn>", lambda e: self._placeholder(False))
        self.entry.bind("<FocusOut>", lambda e: self._placeholder(not self.entry_var.get()))
        self.entry.bind("<Return>", self._submit)
        self.entry.bind("<Button-1>", lambda e: r.focus_force())
        self.entry.bind("<Escape>", lambda e: self.on_stop())

        for w in (outer, top, right, head, self.canvas, self.state_lbl, self.heard):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag)
            w.bind("<ButtonRelease-1>", self._drag_end)
            w.bind("<Button-3>", self._menu)
        self.canvas.bind("<Double-Button-1>", lambda e: self.on_listen())

        self.menu = tk.Menu(r, tearoff=0, bg=PANEL, fg=TEXT, activebackground=CYAN_DIM)
        self.menu.add_command(label="Listen now", command=self.on_listen)
        self.menu.add_command(label="Stop talking", command=self.on_stop)
        self.menu.add_command(label="Mute / unmute mic", command=self._toggle_mute)
        self.menu.add_command(label="Connect phone…", command=self._phone)
        self.menu.add_command(label="Hide (tray icon brings it back)", command=self._hide)
        self.menu.add_separator()
        self.menu.add_command(label="Quit Jarvis", command=self.quit)

        r.update_idletasks()
        pos = self.s.get("hud_position")
        if pos:
            x, y = pos
        else:
            x = r.winfo_screenwidth() - self.W - px(24)
            y = px(24)
        x = max(0, min(int(x), r.winfo_screenwidth() - self.W))
        y = max(0, min(int(y), r.winfo_screenheight() - px(120)))
        self._h = r.winfo_reqheight()
        r.geometry(f"{self.W}x{self._h}+{x}+{y}")
        self._round_corners()
        self._set_state("loading")

    def _round_corners(self):
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            pref = ctypes.c_int(2)  # DWMWCP_ROUND, Windows 11
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        except Exception:
            pass

    def _placeholder(self, show: bool):
        if show and not self.entry_var.get():
            self.entry.configure(fg=MUTED)
            self.entry_var.set("Type a command…")
            self._ph = True
        elif not show and getattr(self, "_ph", False):
            self.entry_var.set("")
            self.entry.configure(fg=TEXT)
            self._ph = False

    # ---------- UI-thread handlers ----------
    def _set_state(self, state):
        self.state = state
        color, label = STATE_LOOK.get(state, (CYAN, state))
        if self.muted and state == "idle":
            color, label = STATE_LOOK["muted"]
        self.state_lbl.configure(text=label, fg=color if state in ("error", "confirm") else TEXT)

    def _set_text(self, widget, text):
        if len(text) > 600:
            text = text[:597] + "…"
        widget.configure(text=text)
        if widget is self.reply:  # no blank gap when there's no reply yet
            if text:
                self.reply.pack(fill="x", pady=(6, 0), before=self.status)
            else:
                self.reply.pack_forget()

    def _show_confirm(self, question, detail, cb):
        self._confirm_cb = cb
        lines = detail.splitlines()
        if len(lines) > 8:
            lines = lines[:8] + [f"… and {len(lines) - 8} more"]
        self.c_q.configure(text=question)
        self.c_d.configure(text="\n".join(lines))
        if detail:
            self.c_d.pack(fill="x", pady=(2, 4), before=self.c_btns)
        else:
            self.c_d.pack_forget()
        self.confirm.pack(fill="x", pady=(8, 0), before=self.entry)
        self._show()
        self._set_state("confirm")

    def _hide_confirm(self):
        self._confirm_cb = None
        self.confirm.pack_forget()

    def _answer(self, value: bool):
        cb, self._confirm_cb = self._confirm_cb, None
        self.confirm.pack_forget()
        if cb:
            cb(value)

    def _submit(self, _event=None):
        text = self.entry_var.get().strip()
        if text and not getattr(self, "_ph", False):
            self.entry_var.set("")
            self.on_text(text)

    def _phone(self):
        import threading

        threading.Thread(target=self.on_phone, daemon=True).start()

    def _toggle_mute(self):
        self.muted = not self.muted
        self.on_mute(self.muted)
        self._set_state(self.state)

    def _menu(self, e):
        self.menu.tk_popup(e.x_root, e.y_root)

    def _drag_start(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _drag(self, e):
        self.root.geometry(f"{self.W}x{self._h}+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def _drag_end(self, _e):
        try:
            self.s.save_user_value("hud_position", [self.root.winfo_x(), self.root.winfo_y()])
        except Exception:
            pass

    def _hide(self):
        self.root.withdraw()

    def _show(self):
        self.root.deiconify()
        self.root.attributes("-topmost", True)

    def toggle(self):
        self.post(lambda: self._hide() if self.root.state() == "normal" else self._show())

    # ---------- the animated ring ----------
    def _draw(self):
        c, k = self.canvas, self.k
        c.delete("all")
        size = RING * k
        cx = cy = size / 2
        t = time.time() - self._t0
        color, _ = STATE_LOOK.get(self.state, (CYAN, ""))
        if self.muted and self.state == "idle":
            color = MUTED
        R = size * 0.46
        # outer ticks
        for i in range(48):
            a = math.radians(i * 7.5)
            r1 = R * (0.93 if i % 4 else 0.88)
            c.create_line(cx + r1 * math.cos(a), cy + r1 * math.sin(a), cx + R * math.cos(a),
                          cy + R * math.sin(a), fill=CYAN_DIM, width=max(1, k))
        speed = {"thinking": 260, "working": 260, "listening": 90, "speaking": 120}.get(self.state, 25)
        spin = (t * speed) % 360
        for i in range(3):  # rotating arc segments
            start = spin + i * 120
            r2 = R * 0.78
            c.create_arc(cx - r2, cy - r2, cx + r2, cy + r2, start=start, extent=70, style="arc",
                         outline=color, width=3 * k)
        for i in range(2):  # counter-rotating inner arcs
            start = -spin * 1.6 + i * 180
            r3 = R * 0.6
            c.create_arc(cx - r3, cy - r3, cx + r3, cy + r3, start=start, extent=110, style="arc",
                         outline=CYAN_DIM if self.state == "idle" else color, width=2 * k)
        if self.state == "listening":
            pulse = 0.25 + 0.75 * min(1.0, self.get_level() * 3)
        elif self.state == "speaking":
            pulse = 0.55 + 0.35 * abs(math.sin(t * 9)) * abs(math.sin(t * 3.3))
        elif self.state in ("thinking", "working", "transcribing"):
            pulse = 0.45 + 0.15 * math.sin(t * 6)
        else:
            pulse = 0.35 + 0.08 * math.sin(t * 2)
        r4 = R * 0.42 * pulse + R * 0.08
        c.create_oval(cx - r4, cy - r4, cx + r4, cy + r4, fill=color, outline="")
        r5 = r4 * 0.55
        c.create_oval(cx - r5, cy - r5, cx + r5, cy + r5, fill="#e9fbff", outline="")

    def _tick(self):
        try:
            while True:
                fn, args = self._q.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        h = self.root.winfo_reqheight()
        if h != self._h:  # grow or shrink with the text, keep the width fixed
            self._h = h
            self.root.geometry(f"{self.W}x{h}+{self.root.winfo_x()}+{self.root.winfo_y()}")
        self._draw()
        self.root.after(33, self._tick)

    # ---------- tray ----------
    def _start_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            return
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((4, 4, 60, 60), outline=(25, 211, 255, 255), width=6)
        d.ellipse((22, 22, 42, 42), fill=(233, 251, 255, 255))
        menu = pystray.Menu(
            pystray.MenuItem("Show / hide HUD", lambda: self.toggle(), default=True),
            pystray.MenuItem("Listen now", lambda: self.on_listen()),
            pystray.MenuItem("Mute / unmute mic", lambda: self.post(self._toggle_mute)),
            pystray.MenuItem("Connect phone…", lambda: self._phone()),
            pystray.MenuItem("Quit Jarvis", lambda: self.post(self.quit)),
        )
        self._tray = pystray.Icon("jarvis", img, "Jarvis", menu)
        self._tray.run_detached()

    def quit(self):
        try:
            if self._tray:
                self._tray.stop()
        except Exception:
            pass
        try:
            self.on_quit()
        finally:
            self.root.destroy()
            os._exit(0)

    def run(self):
        self._start_tray()
        self.root.after(33, self._tick)
        self.root.mainloop()
