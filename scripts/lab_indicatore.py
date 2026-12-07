"""Laboratorio visivo Fase 1: prova dal vivo di bordo luminoso, isola e varianti 'sto pensando'."""
import argparse
import math
import time
import tkinter as tk

import numpy as np

from uno.ui import disegno
from uno.ui.overlay_win32 import (
    Overlay,
    abilita_dpi_awareness,
    area_monitor_principale,
    scala_dpi,
)

_SCENARIO_AUTO = [
    ("ascolto", "A", 2.0),
    ("pensa", "A", 3.0),
    ("parla", "A", 2.5),
    ("avviso", "A", 2.0),
    ("errore", "A", 2.0),
    ("mic_off", "A", 2.0),
    ("conferma", "A", 2.0),
    ("riposo", "A", 1.2),
]

_SMOKE_STEPS = [
    ("ascolto", "A"),
    ("pensa", "A"),
    ("pensa", "B"),
    ("pensa", "C"),
    ("parla", "A"),
    ("errore", "A"),
]


def _stato_bordo(stato_lab: str) -> str:
    if stato_lab in ("ascolto", "pensa", "parla"):
        return stato_lab
    return "spento"


def _vista_isola(stato_lab: str) -> disegno.VistaIsola | None:
    c = disegno.COLORI_DEFAULT
    if stato_lab == "parla":
        return disegno.VistaIsola(
            modo="estesa",
            icona="parla",
            colore=c["parla"],
            testo="Sto controllando i dettagli che mi hai chiesto, dammi un attimo.",
        )
    if stato_lab == "pensa":
        return disegno.VistaIsola(modo="compatta", icona="pensa", colore=c["pensa"][1])
    if stato_lab == "avviso":
        return disegno.VistaIsola(modo="estesa", icona="punto", colore=c["avviso"], testo="Senza rete · 12:15")
    if stato_lab == "errore":
        return disegno.VistaIsola(modo="estesa", icona="punto", colore=c["errore"], testo="Quota Gemini finita · 12:15")
    if stato_lab == "mic_off":
        return disegno.VistaIsola(modo="estesa", icona="mic_off", colore=c["errore"], testo="Microfono spento")
    if stato_lab == "conferma":
        return disegno.VistaIsola(modo="estesa", icona="conferma", colore=c["conferma"], testo="Conferma richiesta")
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Laboratorio visivo indicatore UNO (Fase 1).")
    parser.add_argument("--smoke", action="store_true", help="Esegue un ciclo rapido di verifica (1.5 s) ed esce.")
    args = parser.parse_args()

    abilita_dpi_awareness()
    root = tk.Tk()
    root.title("UNO · Laboratorio indicatore")
    root.configure(bg="#1A1A1F")
    if args.smoke:
        root.withdraw()

    ov_bordo = Overlay()
    ov_isola = Overlay()
    ov_bordo.escludi_da_cattura()
    ov_isola.escludi_da_cattura()

    scala = scala_dpi(ov_isola.hwnd)
    font = disegno.carica_font(scala)
    _, rc_work = area_monitor_principale()
    screen_w = max(320, rc_work[2] - rc_work[0])

    stato_var = tk.StringVar(value="pensa" if not args.smoke else "ascolto")
    variante_var = tk.StringVar(value="A")
    auto_var = tk.BooleanVar(value=False)
    vel_var = tk.DoubleVar(value=1.0)
    alt_var = tk.IntVar(value=14)
    int_var = tk.DoubleVar(value=1.0)

    def _copia_valori() -> None:
        testo = (
            f"UI_BORDO_ALTEZZA = {int(alt_var.get())}\n"
            f'UI_PENSA_VARIANTE = "{variante_var.get()}"\n'
            f"# laboratorio: velocita={vel_var.get():.2f}, intensita={int_var.get():.2f}"
        )
        root.clipboard_clear()
        root.clipboard_append(testo)
        print("\n--- Valori copiati ---\n" + testo + "\n----------------------")

    if not args.smoke:
        frm = tk.Frame(root, bg="#1A1A1F", padx=14, pady=12)
        frm.pack(fill="both", expand=True)

        tk.Label(frm, text="Stato", bg="#1A1A1F", fg="#E5E7EB", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        btn_row = tk.Frame(frm, bg="#1A1A1F")
        btn_row.pack(fill="x", pady=(4, 10))
        stati = [
            ("Riposo", "riposo"), ("Ascolto", "ascolto"), ("Pensa", "pensa"), ("Parla", "parla"),
            ("Avviso", "avviso"), ("Errore", "errore"), ("Mic spento", "mic_off"), ("Conferma", "conferma"),
        ]
        for i, (lbl, val) in enumerate(stati):
            tk.Radiobutton(
                btn_row, text=lbl, variable=stato_var, value=val, indicatoron=False,
                bg="#2A2A33", fg="#F3F4F6", selectcolor="#3D7BFF", activebackground="#3A3A46",
                relief="flat", padx=8, pady=4,
                command=lambda: auto_var.set(False),
            ).grid(row=i // 4, column=i % 4, padx=3, pady=3, sticky="ew")

        tk.Checkbutton(
            frm, text="Scenario automatico", variable=auto_var,
            bg="#1A1A1F", fg="#D1D5DB", selectcolor="#2A2A33", activebackground="#1A1A1F",
        ).pack(anchor="w", pady=(0, 8))

        tk.Label(frm, text='Variante "sto pensando"', bg="#1A1A1F", fg="#E5E7EB", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        var_row = tk.Frame(frm, bg="#1A1A1F")
        var_row.pack(fill="x", pady=(4, 10))
        for lbl, val in [("A · Cometa morbida", "A"), ("B · Convergenza", "B"), ("C · Onda", "C")]:
            tk.Radiobutton(
                var_row, text=lbl, variable=variante_var, value=val,
                bg="#1A1A1F", fg="#D1D5DB", selectcolor="#2A2A33", activebackground="#1A1A1F",
            ).pack(anchor="w")

        for lbl, var, lo, hi, res in [
            ("Velocita'", vel_var, 0.5, 2.0, 0.05),
            ("Altezza bordo (px)", alt_var, 8, 28, 1),
            ("Intensita'", int_var, 0.4, 1.5, 0.05),
        ]:
            tk.Scale(
                frm, label=lbl, variable=var, from_=lo, to=hi, resolution=res, orient="horizontal",
                bg="#1A1A1F", fg="#D1D5DB", troughcolor="#2A2A33", highlightthickness=0, length=300,
            ).pack(fill="x", pady=2)

        tk.Button(
            frm, text="Copia valori", command=_copia_valori,
            bg="#2E7D32", fg="#FFFFFF", relief="flat", padx=12, pady=6,
        ).pack(fill="x", pady=(10, 0))

    t0 = time.monotonic()
    last_t = t0
    last_topmost = t0
    frames = 0

    prev_bordo = "spento"
    curr_bordo = _stato_bordo(stato_var.get())
    trans_t0 = t0
    trans_dur = 0.25 if curr_bordo != "spento" else 0.0

    _, margin, _, _, _ = disegno._metriche_isola(scala)
    pill_h = max(20, int(round(34 * scala)))
    isola_w = float(pill_h)
    isola_v = 0.0
    last_vista_key = None
    expand_t0 = t0

    def _aggiorna_scenario(now: float) -> None:
        if args.smoke:
            idx = min(len(_SMOKE_STEPS) - 1, int((now - t0) / 0.25))
            st, vr = _SMOKE_STEPS[idx]
            stato_var.set(st)
            variante_var.set(vr)
            return
        if not auto_var.get():
            return
        tot = sum(d for _, _, d in _SCENARIO_AUTO)
        tau = (now - t0) % tot
        acc = 0.0
        for st, vr, d in _SCENARIO_AUTO:
            acc += d
            if tau <= acc:
                stato_var.set(st)
                variante_var.set(vr)
                return

    def _tick() -> None:
        nonlocal last_t, last_topmost, frames, prev_bordo, curr_bordo, trans_t0, trans_dur
        nonlocal isola_w, isola_v, last_vista_key, expand_t0

        now = time.monotonic()
        if args.smoke and (now - t0) >= 1.5:
            root.quit()
            return
        dt = max(1e-3, now - last_t)
        last_t = now
        t = now - t0

        _aggiorna_scenario(now)
        stato_lab = stato_var.get()
        var_p = variante_var.get()
        vel = float(vel_var.get())
        alt = int(alt_var.get())
        inten = float(int_var.get())
        livello = 0.35 + 0.55 * abs(math.sin(t * 5.2)) * (0.5 + 0.5 * math.sin(t * 1.9))

        # --- Bordo luminoso ---
        target_b = _stato_bordo(stato_lab)
        if target_b != curr_bordo:
            prev_bordo = curr_bordo
            curr_bordo = target_b
            trans_t0 = now
            if prev_bordo == "spento":
                trans_dur = 0.25
            elif curr_bordo == "spento":
                trans_dur = 0.40
            else:
                trans_dur = 0.18

        k = 1.0 if trans_dur <= 0.0 else min(1.0, (now - trans_t0) / trans_dur)
        if curr_bordo == "spento" and prev_bordo == "spento" or (curr_bordo == "spento" and k >= 1.0):
            ov_bordo.nascondi()
        else:
            kw = dict(altezza=alt, variante_pensa=var_p, velocita=vel, intensita=inten)
            if curr_bordo == "spento":
                img_b = disegno.scala_alpha_bgra(disegno.bordo(prev_bordo, t, livello, screen_w, scala, **kw), 1.0 - k)
            elif prev_bordo == "spento" or k >= 1.0:
                base_b = disegno.bordo(curr_bordo, t, livello, screen_w, scala, **kw)
                img_b = disegno.scala_alpha_bgra(base_b, k) if prev_bordo == "spento" and k < 1.0 else base_b
            else:
                a = disegno.bordo(prev_bordo, t, livello, screen_w, scala, **kw)
                b = disegno.bordo(curr_bordo, t, livello, screen_w, scala, **kw)
                img_b = disegno.mescola_bgra(a, b, k)
            ov_bordo.mostra(img_b, rc_work[0], rc_work[3] - img_b.shape[0])

        # --- Isola ---
        vista = _vista_isola(stato_lab)
        if vista is None:
            ov_isola.nascondi()
            isola_w, isola_v = float(pill_h), 0.0
            last_vista_key = None
        else:
            vkey = (vista.modo, vista.testo)
            if vkey != last_vista_key:
                last_vista_key = vkey
                if vista.modo == "estesa":
                    expand_t0 = now
            target_w = float(disegno.larghezza_target_isola(vista, scala, font))
            isola_w, isola_v = disegno.passo_molla(isola_w, isola_v, target_w, dt)
            alpha_txt = 1.0 if vista.modo != "estesa" else float(np.clip((now - expand_t0 - 0.12) / 0.14, 0.0, 1.0))
            img_i = disegno.isola(
                vista, t, livello, scala, font,
                larghezza_corrente=isola_w, alpha_testo=alpha_txt,
            )
            ix = rc_work[0] + (screen_w - img_i.shape[1]) // 2
            iy = rc_work[1] + int(round(10 * scala)) - margin
            ov_isola.mostra(img_i, ix, iy)

        if (now - last_topmost) >= 0.5:
            ov_bordo.in_primo_piano()
            ov_isola.in_primo_piano()
            last_topmost = now

        frames += 1
        next_t = t0 + frames / 30.0
        root.after(max(1, int(round((next_t - time.monotonic()) * 1000))), _tick)

    def _on_close() -> None:
        root.quit()

    root.protocol("WM_DELETE_WINDOW", _on_close)
    try:
        root.after(0, _tick)
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        ov_bordo.chiudi()
        ov_isola.chiudi()
        try:
            root.destroy()
        except Exception:
            pass
        if args.smoke:
            print(f"[LAB-SMOKE] ok frames={frames} scala={scala:.2f}")


if __name__ == "__main__":
    main()
