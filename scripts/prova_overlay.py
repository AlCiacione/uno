"""Prova tecnica Fase 0: pillola Pillow con ombra a 30 fps su finestra Win32 layered."""
import argparse
import os
import time
import tkinter as tk

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from uno.ui.overlay_win32 import (
    Overlay,
    abilita_dpi_awareness,
    area_monitor_principale,
    conta_oggetti_gdi,
    rgba_a_bgra_premoltiplicato,
    scala_dpi,
)


def _carica_font(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = r"C:\Windows\Fonts\segoeui.ttf"
    if os.path.exists(path):
        return ImageFont.truetype(path, px)
    return ImageFont.load_default()


def _sfondo_pillola(pill_w: int, pill_h: int, margin: int, scala: float) -> Image.Image:
    """Genera sfondo pillola + ombra morbida con supersampling 3x."""
    ss = 3
    w, h = pill_w + 2 * margin, pill_h + 2 * margin
    canvas = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))

    # Ombra spostata 2 px in basso, blur 8 px, alpha 35%
    ombra = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    od = ImageDraw.Draw(ombra)
    dy = int(round(2 * scala * ss))
    x0, y0 = margin * ss, margin * ss
    x1, y1 = (margin + pill_w) * ss - 1, (margin + pill_h) * ss - 1
    r = (pill_h * ss) // 2
    od.rounded_rectangle([x0, y0 + dy, x1, y1 + dy], radius=r, fill=(0, 0, 0, int(255 * 0.35)))
    ombra = ombra.filter(ImageFilter.GaussianBlur(radius=8 * scala * ss))

    # Corpo pillola #1C1C21 al 94% + bordo interno 1 px #FFFFFF all'8%
    pd = ImageDraw.Draw(canvas)
    pd.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=(0x1C, 0x1C, 0x21, int(255 * 0.94)))
    pd.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=r,
        outline=(255, 255, 255, int(255 * 0.08)),
        width=max(1, int(round(1 * scala * ss))),
    )
    comp = Image.alpha_composite(ombra, canvas)
    return comp.resize((w, h), Image.Resampling.LANCZOS)


def main() -> None:
    parser = argparse.ArgumentParser(description="Prova tecnica overlay Win32 layered (Fase 0).")
    parser.add_argument("--durata", type=float, default=10.0, help="Durata della prova in secondi (default: 10).")
    args = parser.parse_args()

    abilita_dpi_awareness()
    root = tk.Tk()
    root.withdraw()

    overlay = Overlay()
    esclusa = overlay.escludi_da_cattura()
    scala = scala_dpi(overlay.hwnd)
    _, rc_work = area_monitor_principale()

    font = _carica_font(max(10, int(round(13 * scala))))
    testo = "UNO · Prova overlay liscio"
    tmp_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bbox = tmp_draw.textbbox((0, 0), testo, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    pill_h = int(round(34 * scala))
    margin = int(round(18 * scala))
    pad_x = int(round(14 * scala))
    icon_box = int(round(18 * scala))
    gap = int(round(8 * scala))
    pill_w = pad_x + icon_box + gap + text_w + pad_x

    sfondo = _sfondo_pillola(pill_w, pill_h, margin, scala)
    # Testo disegnato a 1x sopra lo sfondo già ridotto
    sfondo_testo = sfondo.copy()
    td = ImageDraw.Draw(sfondo_testo)
    tx = margin + pad_x + icon_box + gap
    ty = margin + (pill_h - text_h) // 2 - bbox[1]
    td.text((tx, ty), testo, font=font, fill=(242, 244, 248, 255))

    x = rc_work[0] + (rc_work[2] - rc_work[0] - sfondo.width) // 2
    y = rc_work[1] + int(round(10 * scala)) - margin

    gdi_start = conta_oggetti_gdi()
    gdi_warmup = None
    t0 = time.monotonic()
    last_topmost = t0
    frames = 0
    print(f"[PROVA] scala={scala:.2f} escludi_da_cattura={esclusa} gdi_start={gdi_start} durata={args.durata:.1f}s")

    def _tick() -> None:
        nonlocal frames, last_topmost, gdi_warmup
        now = time.monotonic()
        if (now - t0) >= args.durata:
            root.quit()
            return

        frame = sfondo_testo.copy()
        d = ImageDraw.Draw(frame)
        pulse = 0.5 + 0.5 * np.sin((now - t0) * 4.5)
        r = (3.5 + 3.0 * pulse) * scala
        cx = margin + pad_x + icon_box / 2
        cy = margin + pill_h / 2
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(0x3D, 0x7B, 0xFF, 255))

        bgra = rgba_a_bgra_premoltiplicato(np.asarray(frame, dtype=np.uint8))
        overlay.mostra(bgra, x, y)
        frames += 1
        if frames == 5:
            gdi_warmup = conta_oggetti_gdi()

        if (now - last_topmost) >= 0.5:
            overlay.in_primo_piano()
            last_topmost = now

        # Compensa lo scarto del timer Windows (tick ~15.6 ms) per restare intorno a 30 fps.
        next_t = t0 + frames / 30.0
        delay_ms = max(1, int(round((next_t - time.monotonic()) * 1000)))
        root.after(delay_ms, _tick)

    try:
        root.after(0, _tick)
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        elapsed = max(1e-6, time.monotonic() - t0)
        gdi_before_close = conta_oggetti_gdi()
        overlay.chiudi()
        gdi_end = conta_oggetti_gdi()
        try:
            root.destroy()
        except Exception:
            pass
        leak = gdi_before_close - (gdi_warmup if gdi_warmup is not None else gdi_start)
        print(
            f"[PROVA] frames={frames} fps={frames / elapsed:.1f} "
            f"gdi_start={gdi_start} gdi_warmup={gdi_warmup} gdi_before_close={gdi_before_close} "
            f"gdi_end={gdi_end} leak_per_run={leak:+d}"
        )


if __name__ == "__main__":
    main()
