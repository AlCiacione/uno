"""Coordinatore UI: gestisce i due overlay Win32 (bordo + isola), popup WYHIWR e dialoghi Tk."""
from datetime import datetime
import os
import queue
import threading
import time
import tkinter as tk

import numpy as np

from .. import config
from ..core import security, state
from ..core.events import Priority
from ..core.state import AgentPhase
from . import disegno
from .overlay_win32 import Overlay, area_monitor_principale, scala_dpi
from .tray import TrayIcon
from .vista import Condizione, scegli_vista

_TTS_SCALE = 0.4  # la voce TTS ha RMS ~2-3x il microfono: stesso gain, meno saturazione


class StatusUI:
    """Coordina bordo luminoso, isola e dialoghi Tk (WYHIWR, microfono, comandi)."""

    def __init__(self, on_quit, *, avvia_tray: bool = True):
        self._on_quit = on_quit
        self._on_restart = None
        self._quit_requested = threading.Event()
        self._ui_actions: queue.Queue = queue.Queue()

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = self._report_tk_exception

        self._ov_bordo = Overlay()
        self._ov_isola = Overlay()
        self._ov_bordo.escludi_da_cattura()
        self._ov_isola.escludi_da_cattura()
        self._tray = TrayIcon(self) if avvia_tray else None
        if self._tray is not None:
            self._tray.start()

        self._rc_mon = (0, 0, 1920, 1080)
        self._rc_work = (0, 0, 1920, 1032)
        self._scala = 1.0
        self._font = disegno.carica_font(1.0)
        self._pill_h = 34
        self._margin = 18
        self._aggiorna_geometria()

        self._flag_ts: dict[str, tuple[float, str]] = {}
        self._last_phase = state.phase
        self._fine_parla_ts = 0.0
        self._pulse = 0.0

        self._prev_bordo = "spento"
        self._curr_bordo = "spento"
        self._trans_t0 = 0.0
        self._trans_dur = 0.0

        self._isola_w = float(self._pill_h)
        self._isola_v = 0.0
        self._last_isola_key = None
        self._expand_t0 = 0.0
        self._last_static_key = None

        now = time.monotonic()
        self._t0 = now
        self._last_tick = now
        self._last_topmost = now
        self._last_geom = now

        self._wyhiwr_win = None
        self._wyhiwr_deadline = 0.0
        self._wyhiwr_countdown_lbl = None

        self._tick()

    def esegui_su_ui(self, fn) -> None:
        """Accoda una callback da eseguire sul thread Tk (usato dalla tray in Fase 4)."""
        self._ui_actions.put(fn)

    def _aggiorna_geometria(self) -> None:
        self._rc_mon, self._rc_work = area_monitor_principale()
        self._scala = scala_dpi(self._ov_isola.hwnd)
        self._font = disegno.carica_font(self._scala)
        self._pill_h, self._margin, _, _, _ = disegno._metriche_isola(self._scala)

    def _condizioni_correnti(self, now: float) -> list[Condizione]:
        for nome in ("mic_assente", "mic_off"):
            attivo = bool(getattr(state, nome))
            if attivo and nome not in self._flag_ts:
                self._flag_ts[nome] = (now, datetime.now().strftime("%H:%M"))
            elif not attivo and nome in self._flag_ts:
                self._flag_ts.pop(nome, None)

        out = [
            Condizione(codice=c, livello=lv, testo=txt, da_quando=ts, ora_testo=hhmm)
            for c, lv, txt, ts, hhmm in state.condizioni_attive()
        ]
        if "mic_assente" in self._flag_ts:
            ts, hhmm = self._flag_ts["mic_assente"]
            out.append(Condizione("mic_assente", "errore", "Microfono assente", ts, hhmm))
        if "mic_off" in self._flag_ts:
            ts, hhmm = self._flag_ts["mic_off"]
            out.append(Condizione("mic_off", "info", "Microfono spento", ts, hhmm))
        return out

    def stop_tray(self) -> None:
        """Ferma l'icona nella tray (chiamato allo shutdown per non lasciare icone fantasma)."""
        if self._tray is not None:
            self._tray.stop()

    def request_quit(self):
        """Chiamabile da qualunque thread: segnala al mainloop Tk di chiudersi."""
        self._quit_requested.set()

    def _quit(self):
        """Chiusura pulita di UNO."""
        try:
            self._on_quit()
        except Exception:
            pass
        threading.Timer(8.0, os._exit, [0]).start()

    def _report_tk_exception(self, exc_type, exc_val, exc_tb) -> None:
        from ..logging_setup import logger

        logger.error("Eccezione Tkinter non gestita", exc_info=(exc_type, exc_val, exc_tb))

    def _riavvia(self) -> None:
        """Richiede riavvio pulito del processo."""
        if self._on_restart is not None:
            try:
                self._on_restart()
                return
            except Exception:
                pass
        self._quit()

    def _apri_ultimo_turno(self) -> None:
        """Finestra con le ultime 5 coppie di dialogo in live.history."""
        from ..llm import live

        s = self._scala
        px = lambda n: max(1, int(round(n * s)))
        win = tk.Toplevel(self.root)
        win.title("Ultimo turno")
        win.attributes("-topmost", True)
        win.configure(bg="#1E1E24", padx=px(12), pady=px(10))
        voci = list(live.history)[-10:]
        if not voci:
            tk.Label(
                win, text="Nessuna conversazione recente.", bg="#1E1E24", fg="#AAAAAA", anchor="w"
            ).pack(fill="x")
            return
        for msg in voci:
            ruolo = "Tu" if msg.get("role") == "user" else "UNO"
            colore = "#81D4FA" if ruolo == "Tu" else "#A5D6A7"
            testo = str(msg.get("content") or "")
            row = tk.Frame(win, bg="#1E1E24")
            row.pack(fill="x", pady=px(2))
            tk.Label(row, text=f"{ruolo}:", bg="#1E1E24", fg=colore, width=6, anchor="nw").pack(side="left")
            tk.Label(
                row, text=testo, bg="#1E1E24", fg="#F5F5F5", justify="left",
                anchor="w", wraplength=px(460),
            ).pack(side="left", fill="x", expand=True)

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
        s = self._scala
        px = lambda n: max(1, int(round(n * s)))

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

        frame = tk.Frame(win, bg="#1E1E24", padx=px(10), pady=px(8))
        frame.pack(fill="both", expand=True)

        if tainted:
            src_txt = f" ({', '.join(sources[:3])})" if sources else ""
            tk.Label(
                frame,
                text=f"DATI ESTERNI NON FIDATI{src_txt}",
                bg="#B00020",
                fg="#FFFFFF",
                font=("Segoe UI", 8, "bold"),
                padx=px(6),
                pady=px(2),
            ).pack(fill="x", pady=(0, px(6)))

        if ui_only:
            tk.Label(
                frame,
                text="CONFERMA SOLO VIA CLICK (no voce)",
                bg="#E65100",
                fg="#FFFFFF",
                font=("Segoe UI", 8, "bold"),
                padx=px(6),
                pady=px(2),
            ).pack(fill="x", pady=(0, px(6)))

        full_text = f"Confermi: {summary}"
        if len(full_text) > 220 or "\n" in full_text:
            text_frame = tk.Frame(frame, bg="#1E1E24")
            text_frame.pack(fill="both", expand=True, pady=(0, px(4)))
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
                wraplength=px(310),
                justify="left",
            ).pack(anchor="w", pady=(0, px(4)))

        cd_lbl = tk.Label(
            frame,
            text=f"Scade tra {int(ttl)}s",
            bg="#1E1E24",
            fg="#AAAAAA",
            font=("Segoe UI", 8),
        )
        cd_lbl.pack(anchor="w", pady=(0, px(6)))
        self._wyhiwr_countdown_lbl = cd_lbl

        btns = tk.Frame(frame, bg="#1E1E24")
        btns.pack(fill="x")
        tk.Button(
            btns,
            text="Conferma",
            bg="#2E7D32",
            fg="#FFFFFF",
            relief="flat",
            padx=px(8),
            command=lambda: self._emit_wyhiwr_decision(
                "wyhiwr_decision",
                {"decision": "confirm", "action_id": action_id, "sha256_hash": sha_hash, "tool_name": tool_name},
            ),
        ).pack(side="left", padx=(0, px(4)))

        if allow_bin and not tainted:
            tk.Button(
                btns,
                text="Consenti sempre",
                bg="#1565C0",
                fg="#FFFFFF",
                relief="flat",
                padx=px(8),
                command=lambda: self._emit_wyhiwr_decision(
                    "wyhiwr_decision",
                    {"decision": "allow_always", "action_id": action_id, "sha256_hash": sha_hash},
                ),
            ).pack(side="left", padx=(0, px(4)))

        tk.Button(
            btns,
            text="Annulla",
            bg="#444444",
            fg="#FFFFFF",
            relief="flat",
            padx=px(8),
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
                padx=px(8),
                command=lambda: self._emit_wyhiwr_decision("reset_session", {}),
            ).pack(side="right")

        win.update_idletasks()
        pw = win.winfo_reqwidth()
        x = self._rc_work[0] + max(10, (self._rc_work[2] - self._rc_work[0] - pw) // 2)
        y = self._rc_work[1] + px(10 + 34 + 10)
        win.geometry(f"+{x}+{y}")
        self._wyhiwr_win = win

    def _apri_comandi_consentiti(self):
        """Finestra per revocare i binari salvati in [Consenti sempre]."""
        s = self._scala
        px = lambda n: max(1, int(round(n * s)))
        win = tk.Toplevel(self.root)
        win.title("Comandi consentiti")
        win.attributes("-topmost", True)
        win.configure(bg="#1E1E24", padx=px(10), pady=px(8))
        box = tk.Frame(win, bg="#1E1E24")
        box.pack(fill="both", expand=True)

        def _ricostruisci():
            for child in box.winfo_children():
                child.destroy()
            elenco = sorted(security.load_shell_allow())
            if not elenco:
                tk.Label(box, text="Nessun comando consentito.", bg="#1E1E24", fg="#AAAAAA").pack(pady=px(4))
                return
            for b in elenco:
                row = tk.Frame(box, bg="#1E1E24")
                row.pack(fill="x", pady=px(2))
                tk.Label(row, text=b, bg="#1E1E24", fg="#F5F5F5", width=22, anchor="w").pack(side="left")
                tk.Button(
                    row, text="Rimuovi", bg="#B00020", fg="#FFFFFF", relief="flat", padx=px(6),
                    command=lambda nome=b: (security.remove_shell_allow(nome), _ricostruisci()),
                ).pack(side="right")

        _ricostruisci()

    def _apri_scelta_microfono(self):
        """Finestra per selezionare il microfono preferito e salvarlo in preferenze.json."""
        from ..audio import vad
        s = self._scala
        px = lambda n: max(1, int(round(n * s)))
        win = tk.Toplevel(self.root)
        win.title("Microfono")
        win.attributes("-topmost", True)
        win.configure(bg="#1E1E24", padx=px(10), pady=px(8))
        prefs = vad.carica_preferenze()
        corrente = prefs.get("input_device", "")

        def _seleziona(nome: str):
            p = vad.carica_preferenze()
            p["input_device"] = nome
            vad.salva_preferenze(p)
            threading.Thread(
                target=vad.riapri_audio_coordinato,
                kwargs={"input_device": nome or None},
                daemon=True,
                name="uno-mic-switch",
            ).start()
            win.destroy()

        for label, dev_val in [("Predefinito di sistema", ""), *[(n, n) for _idx, n in vad.elenca_microfoni()]]:
            attivo = dev_val == corrente
            tk.Button(
                win,
                text=("✓ " if attivo else "  ") + label,
                bg="#2C3E50" if attivo else "#2A2A32",
                fg="#FFFFFF",
                relief="flat",
                anchor="w",
                padx=px(8),
                pady=px(4),
                command=lambda v=dev_val: _seleziona(v),
            ).pack(fill="x", pady=px(2))

    def _tick(self):
        """Loop UI adattivo: 30 fps quando visibile/animato, 250 ms a riposo."""
        if self._quit_requested.is_set():
            self._close_wyhiwr_popup()
            self.stop_tray()
            self._ov_bordo.chiudi()
            self._ov_isola.chiudi()
            try:
                self.root.quit()
                self.root.destroy()
            except Exception:
                pass
            return

        while True:
            try:
                fn = self._ui_actions.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass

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

        now = time.monotonic()
        dt = max(1e-3, now - self._last_tick)
        self._last_tick = now
        t = now - self._t0

        if (now - self._last_geom) >= 2.0:
            self._aggiorna_geometria()
            self._last_geom = now

        if self._last_phase == AgentPhase.SPEAKING and state.phase != AgentPhase.SPEAKING:
            self._fine_parla_ts = now
        self._last_phase = state.phase

        condizioni = self._condizioni_correnti(now)
        if self._tray is not None:
            self._tray.aggiorna(state.phase, condizioni)
        vista = scegli_vista(
            state.phase,
            condizioni,
            self._wyhiwr_win is not None,
            state.sottotitolo,
            state.sottotitolo_ts,
            self._fine_parla_ts,
            state.tool_in_corso,
            state.tts_level,
            state.pc_state.is_fullscreen,
            now,
            testo_utente=state.testo_utente,
            mostra_sottotitoli=config.UI_SOTTOTITOLI,
            isola_in_ascolto=config.UI_ISOLA_IN_ASCOLTO,
            colori=config.UI_COLORI,
        )

        # Smoothing esponenziale volume microfono/voce
        if vista.bordo_volume == "mic":
            target_v = state.mic_level
        elif vista.bordo_volume == "tts":
            target_v = state.tts_level * _TTS_SCALE
        else:
            target_v = 0.0
        target_v = min(1.0, target_v * config.UI_GUADAGNO_VOLUME)
        self._pulse += (target_v - self._pulse) * (0.6 if target_v > self._pulse else 0.15)

        # --- Bordo luminoso ---
        target_b = vista.bordo_stato
        if target_b != self._curr_bordo:
            self._prev_bordo = self._curr_bordo
            self._curr_bordo = target_b
            self._trans_t0 = now
            if self._prev_bordo == "spento":
                self._trans_dur = 0.25
            elif self._curr_bordo == "spento":
                self._trans_dur = 0.40
            else:
                self._trans_dur = 0.18

        k = 1.0 if self._trans_dur <= 0.0 else min(1.0, (now - self._trans_t0) / self._trans_dur)
        bordo_attivo = not (
            (self._curr_bordo == "spento" and self._prev_bordo == "spento")
            or (self._curr_bordo == "spento" and k >= 1.0)
        )
        if not bordo_attivo:
            self._ov_bordo.nascondi()
        else:
            area_b = self._rc_mon if state.pc_state.is_fullscreen else self._rc_work
            w_b = max(4, area_b[2] - area_b[0])
            kw = dict(
                altezza=config.UI_BORDO_ALTEZZA,
                variante_pensa=config.UI_PENSA_VARIANTE,
                velocita=1.0,
                intensita=config.UI_BORDO_INTENSITA,
                colori=config.UI_COLORI,
            )
            if self._curr_bordo == "spento":
                img_b = disegno.scala_alpha_bgra(
                    disegno.bordo(self._prev_bordo, t, self._pulse, w_b, self._scala, **kw),
                    1.0 - k,
                )
            elif self._prev_bordo == "spento" or k >= 1.0:
                base_b = disegno.bordo(self._curr_bordo, t, self._pulse, w_b, self._scala, **kw)
                img_b = (
                    disegno.scala_alpha_bgra(base_b, k)
                    if self._prev_bordo == "spento" and k < 1.0
                    else base_b
                )
            else:
                a = disegno.bordo(self._prev_bordo, t, self._pulse, w_b, self._scala, **kw)
                b = disegno.bordo(self._curr_bordo, t, self._pulse, w_b, self._scala, **kw)
                img_b = disegno.mescola_bgra(a, b, k)
            self._ov_bordo.mostra(img_b, area_b[0], area_b[3] - img_b.shape[0])

        # --- Isola ---
        vi = vista.isola
        if vi is None:
            self._ov_isola.nascondi()
            self._isola_w = float(self._pill_h)
            self._isola_v = 0.0
            self._last_isola_key = None
            self._last_static_key = None
        else:
            vkey = (vi.modo, vi.testo)
            if vkey != self._last_isola_key:
                self._last_isola_key = vkey
                if vi.modo == "estesa":
                    self._expand_t0 = now
            target_w = float(disegno.larghezza_target_isola(vi, self._scala, self._font))
            self._isola_w, self._isola_v = disegno.passo_molla(self._isola_w, self._isola_v, target_w, dt)
            alpha_txt = (
                1.0
                if vi.modo != "estesa"
                else float(np.clip((now - self._expand_t0 - 0.12) / 0.14, 0.0, 1.0))
            )
            statico = (
                vi.icona == "mic_off"
                and abs(self._isola_w - target_w) < 0.3
                and abs(self._isola_v) < 0.1
                and (vi.modo != "estesa" or alpha_txt >= 1.0)
            )
            skey = (vi, round(self._isola_w, 1), round(alpha_txt, 2), self._scala) if statico else None
            if not statico or skey != self._last_static_key:
                img_i = disegno.isola(
                    vi, t, self._pulse, self._scala, self._font,
                    larghezza_corrente=self._isola_w, alpha_testo=alpha_txt,
                )
                ix = self._rc_work[0] + (self._rc_work[2] - self._rc_work[0] - img_i.shape[1]) // 2
                iy = self._rc_work[1] + int(round(10 * self._scala)) - self._margin
                self._ov_isola.mostra(img_i, ix, iy)
                self._last_static_key = skey

        if (bordo_attivo or vi is not None) and (now - self._last_topmost) >= 0.5:
            self._ov_bordo.in_primo_piano()
            self._ov_isola.in_primo_piano()
            self._last_topmost = now

        attivo = bordo_attivo or vi is not None or self._wyhiwr_win is not None
        self.root.after(33 if attivo else 250, self._tick)

    def run(self):
        """Avvia il mainloop Tkinter (bloccante, thread principale)."""
        self.root.mainloop()
