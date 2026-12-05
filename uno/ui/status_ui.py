"""Overlay Tkinter dell'interfaccia: pallino di stato sempre in primo piano."""
import os
import threading
import time
import tkinter as tk

from .. import config
from ..core import security, state
from ..core.events import Priority

_KEY = "#010203"          # colore chiave reso trasparente: resta visibile solo il cerchio
_TTS_SCALE = 0.4          # la voce TTS ha RMS ~2-3x il microfono: stesso gain, meno saturazione


class StatusUI:
    """Pallino in alto a destra: colore = stato di Uno, raggio = volume."""

    def __init__(self, on_quit):
        s = config.UI_SIZE
        self._on_quit = on_quit
        self._quit_requested = threading.Event()
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-transparentcolor", _KEY)
        w = self.root.winfo_screenwidth()
        self.root.geometry(f"{s}x{s}+{w - s - 20}+20")
        self.root.configure(bg=_KEY)

        self.canvas = tk.Canvas(self.root, width=s, height=s, bg=_KEY, highlightthickness=0)
        self.canvas.pack()
        self.color = config.UI_COLOR_IDLE
        self.circle = self.canvas.create_oval(0, 0, 0, 0, fill=self.color, outline="")
        self.pulse = 0.0

        self.muted_var = tk.BooleanVar(value=state.muted)
        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_checkbutton(label="Muto", variable=self.muted_var,
                                  command=lambda: setattr(state, "muted", self.muted_var.get()))
        self.menu.add_command(label="Comandi consentiti…", command=self._apri_comandi_consentiti)
        self.menu.add_command(label="Apri log", command=lambda: os.startfile(config.LOG_DIR))
        self.menu.add_separator()
        self.menu.add_command(label="Esci", command=self._quit)
        self.canvas.bind("<Button-3>", self._popup)

        self._wyhiwr_win = None
        self._wyhiwr_deadline = 0.0
        self._wyhiwr_countdown_lbl = None

        self._tick()

    def _popup(self, event):
        """Mostra il menu contestuale (tasto destro) e lo richiude in modo pulito."""
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def request_quit(self):
        """Chiamabile da qualunque thread: segnala al mainloop Tk di chiudersi."""
        self._quit_requested.set()

    def _quit(self):
        """Voce di menu 'Esci'."""
        try:
            self._on_quit()
        except Exception:
            pass
        # Watchdog di emergenza se un thread non si chiude entro 8s.
        threading.Timer(8.0, os._exit, [0]).start()

    def _close_wyhiwr_popup(self):
        if self._wyhiwr_win is not None:
            try:
                self._wyhiwr_win.destroy()
            except Exception:
                pass
        self._wyhiwr_win = None
        self._wyhiwr_countdown_lbl = None
        self._wyhiwr_deadline = 0.0

    def _emit_wyhiwr_decision(self, kind: str, payload: dict):
        self._close_wyhiwr_popup()
        if state.event_bus is not None:
            state.event_bus.emit_threadsafe(Priority.USER_VOICE, kind, payload, source="ui")

    def _show_wyhiwr_popup(self, payload: dict):
        self._close_wyhiwr_popup()
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="#1E1E24", highlightbackground="#444455", highlightthickness=1)

        tool_name = payload.get("tool_name", "")
        action_id = payload.get("action_id", "")
        sha_hash = payload.get("sha256_hash", "")
        summary = payload.get("literal_summary", "")
        tainted = bool(payload.get("tainted_warning"))
        ui_only = bool(payload.get("ui_only"))
        sources = payload.get("taint_sources") or []
        allow_bin = payload.get("allow_always_binary")
        ttl = float(payload.get("ttl") or config.CONFERMA_WYHIWR_TTL)
        self._wyhiwr_deadline = time.monotonic() + ttl

        frame = tk.Frame(win, bg="#1E1E24", padx=10, pady=8)
        frame.pack(fill="both", expand=True)

        if tainted:
            src_txt = f" ({', '.join(sources[:3])})" if sources else ""
            tk.Label(
                frame,
                text=f"DATI ESTERNI NON FIDATI{src_txt}",
                bg="#B00020",
                fg="#FFFFFF",
                font=("Segoe UI", 8, "bold"),
                padx=6,
                pady=2,
            ).pack(fill="x", pady=(0, 6))

        if ui_only:
            tk.Label(
                frame,
                text="CONFERMA SOLO VIA CLICK (no voce)",
                bg="#E65100",
                fg="#FFFFFF",
                font=("Segoe UI", 8, "bold"),
                padx=6,
                pady=2,
            ).pack(fill="x", pady=(0, 6))

        full_text = f"Confermi: {summary}"
        if len(full_text) > 220 or "\n" in full_text:
            text_frame = tk.Frame(frame, bg="#1E1E24")
            text_frame.pack(fill="both", expand=True, pady=(0, 4))
            lines = min(10, max(4, full_text.count("\n") + len(full_text) // 44 + 1))
            txt = tk.Text(
                text_frame,
                width=46,
                height=lines,
                wrap="word",
                bg="#15151A",
                fg="#F5F5F5",
                font=("Segoe UI", 9),
                relief="flat",
                borderwidth=0,
            )
            sb = tk.Scrollbar(text_frame, orient="vertical", command=txt.yview)
            txt.configure(yscrollcommand=sb.set)
            txt.insert("1.0", full_text)
            txt.configure(state="disabled")
            txt.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
        else:
            tk.Label(
                frame,
                text=full_text,
                bg="#1E1E24",
                fg="#F5F5F5",
                font=("Segoe UI", 9),
                wraplength=310,
                justify="left",
            ).pack(anchor="w", pady=(0, 4))

        cd_lbl = tk.Label(
            frame,
            text=f"Scade tra {int(ttl)}s",
            bg="#1E1E24",
            fg="#AAAAAA",
            font=("Segoe UI", 8),
        )
        cd_lbl.pack(anchor="w", pady=(0, 6))
        self._wyhiwr_countdown_lbl = cd_lbl

        btns = tk.Frame(frame, bg="#1E1E24")
        btns.pack(fill="x")
        tk.Button(
            btns,
            text="Conferma",
            bg="#2E7D32",
            fg="#FFFFFF",
            relief="flat",
            padx=8,
            command=lambda: self._emit_wyhiwr_decision(
                "wyhiwr_decision",
                {"decision": "confirm", "action_id": action_id, "sha256_hash": sha_hash, "tool_name": tool_name},
            ),
        ).pack(side="left", padx=(0, 4))

        if allow_bin and not tainted:
            tk.Button(
                btns,
                text="Consenti sempre",
                bg="#1565C0",
                fg="#FFFFFF",
                relief="flat",
                padx=8,
                command=lambda: self._emit_wyhiwr_decision(
                    "wyhiwr_decision",
                    {"decision": "allow_always", "action_id": action_id, "sha256_hash": sha_hash},
                ),
            ).pack(side="left", padx=(0, 4))

        tk.Button(
            btns,
            text="Annulla",
            bg="#444444",
            fg="#FFFFFF",
            relief="flat",
            padx=8,
            command=lambda: self._emit_wyhiwr_decision(
                "wyhiwr_decision",
                {"decision": "cancel", "action_id": action_id},
            ),
        ).pack(side="left")

        if tainted and tool_name != "nuova_sessione":
            tk.Button(
                btns,
                text="Nuova sessione",
                bg="#6A1B9A",
                fg="#FFFFFF",
                relief="flat",
                padx=8,
                command=lambda: self._emit_wyhiwr_decision("reset_session", {}),
            ).pack(side="right")

        win.update_idletasks()
        sw = self.root.winfo_screenwidth()
        pw = win.winfo_reqwidth()
        x = max(10, sw - pw - 20)
        y = 20 + config.UI_SIZE + 8
        win.geometry(f"+{x}+{y}")
        self._wyhiwr_win = win

    def _apri_comandi_consentiti(self):
        """Finestra per revocare i binari salvati in [Consenti sempre]."""
        win = tk.Toplevel(self.root)
        win.title("Comandi consentiti")
        win.attributes("-topmost", True)
        win.configure(bg="#1E1E24", padx=10, pady=8)
        box = tk.Frame(win, bg="#1E1E24")
        box.pack(fill="both", expand=True)

        def _ricostruisci():
            for child in box.winfo_children():
                child.destroy()
            elenco = sorted(security.load_shell_allow())
            if not elenco:
                tk.Label(box, text="Nessun comando consentito.", bg="#1E1E24", fg="#AAAAAA").pack(pady=4)
                return
            for b in elenco:
                row = tk.Frame(box, bg="#1E1E24")
                row.pack(fill="x", pady=2)
                tk.Label(row, text=b, bg="#1E1E24", fg="#F5F5F5", width=22, anchor="w").pack(side="left")
                tk.Button(
                    row, text="Rimuovi", bg="#B00020", fg="#FFFFFF", relief="flat", padx=6,
                    command=lambda nome=b: (security.remove_shell_allow(nome), _ricostruisci()),
                ).pack(side="right")

        _ricostruisci()

    def _tick(self):
        """Loop UI a ~30fps (after 33ms): aggiorna colore/raggio del pallino e popup WYHIWR."""
        if self._quit_requested.is_set():
            self._close_wyhiwr_popup()
            try:
                self.root.quit()
                self.root.destroy()
            except Exception:
                pass
            return
        for item in state.poll_wyhiwr_ui():
            if item is None:
                self._close_wyhiwr_popup()
            elif isinstance(item, dict):
                self._show_wyhiwr_popup(item)
        if self._wyhiwr_win is not None and self._wyhiwr_countdown_lbl is not None:
            rem = int(round(self._wyhiwr_deadline - time.monotonic()))
            if rem <= 0:
                self._close_wyhiwr_popup()
            else:
                self._wyhiwr_countdown_lbl.config(text=f"Scade tra {rem}s")
        for color in state.poll_status():
            self.color = color
        if self.color == config.UI_COLOR_LISTEN:
            target = state.mic_level
        elif self.color == config.UI_COLOR_SPEAK:
            target = state.tts_level * _TTS_SCALE
        else:
            target = 0.0
        target = min(1.0, target * config.UI_PULSE_GAIN)
        # Smoothing esponenziale: attacco rapido (0.6), rilascio lento (0.15)
        # verso il target ad ogni tick, cosi' il raggio non sfarfalla a scatti.
        self.pulse += (target - self.pulse) * (0.6 if target > self.pulse else 0.15)

        if self.muted_var.get() != state.muted:
            self.muted_var.set(state.muted)
        s = config.UI_SIZE
        base, top = s * 0.2, s / 2 - 2  # -2: spazio per il bordo del muto
        r = base + (top - base) * self.pulse
        c = s / 2
        self.canvas.coords(self.circle, c - r, c - r, c + r, c + r)
        self.canvas.itemconfig(self.circle, fill=self.color,
                               outline="#888888" if state.muted else "", width=2)
        self.root.after(33, self._tick)

    def run(self):
        """Avvia il mainloop Tkinter (bloccante, thread principale)."""
        self.root.mainloop()
