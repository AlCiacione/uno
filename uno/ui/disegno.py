"""Funzioni pure di disegno per bordo luminoso e isola (BGRA premoltiplicato uint8)."""
from dataclasses import dataclass
from functools import lru_cache
import math
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

COLORI_DEFAULT = {
    "ascolto": "#33D1FF",
    "pensa": ("#9C7CFF", "#4FC3FF"),
    "parla": "#3D7BFF",
    "conferma": "#FFB300",
    "avviso": "#FF9800",
    "errore": "#FF3B30",
}


@dataclass(frozen=True)
class VistaIsola:
    """Descrizione puramente visiva di cosa disegnare nell'isola."""

    modo: str  # "compatta" | "estesa"
    icona: str  # "parla" | "pensa" | "mic_off" | "punto" | "conferma"
    colore: str
    testo: str = ""
    larghezza_max: int = 560


def _hex_rgb(colore: str) -> tuple[int, int, int]:
    s = colore.lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def _rgba_a_bgra_premoltiplicato(rgba: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgba, dtype=np.uint8)
    out = np.empty_like(arr)
    a = arr[:, :, 3].astype(np.uint16)
    out[:, :, 0] = ((arr[:, :, 2].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
    out[:, :, 1] = ((arr[:, :, 1].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
    out[:, :, 2] = ((arr[:, :, 0].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
    out[:, :, 3] = arr[:, :, 3]
    return np.ascontiguousarray(out)


@lru_cache(maxsize=16)
def _carica_font_px(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = r"C:\Windows\Fonts\segoeui.ttf"
    if os.path.exists(path):
        return ImageFont.truetype(path, px)
    return ImageFont.load_default()


def carica_font(scala: float = 1.0) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Carica Segoe UI scalato per il fattore DPI (con cache)."""
    return _carica_font_px(max(10, int(round(13.0 * scala))))


def mescola_bgra(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
    """Dissolvenza incrociata lineare tra due frame BGRA premoltiplicati della stessa forma."""
    kk = float(np.clip(k, 0.0, 1.0))
    if kk <= 0.0:
        return a
    if kk >= 1.0:
        return b
    out = np.rint((1.0 - kk) * a.astype(np.float32) + kk * b.astype(np.float32))
    out_u8 = np.clip(out, 0, 255).astype(np.uint8)
    out_u8[:, :, :3] = np.minimum(out_u8[:, :, :3], out_u8[:, :, 3:4])
    return np.ascontiguousarray(out_u8)


def scala_alpha_bgra(img: np.ndarray, fattore: float) -> np.ndarray:
    """Scala l'opacita' complessiva di un frame BGRA premoltiplicato (fade-in / fade-out)."""
    f = float(np.clip(fattore, 0.0, 1.0))
    if f >= 1.0:
        return img
    if f <= 0.0:
        return np.zeros_like(img)
    out = np.clip(np.rint(img.astype(np.float32) * f), 0, 255).astype(np.uint8)
    out[:, :, :3] = np.minimum(out[:, :, :3], out[:, :, 3:4])
    return np.ascontiguousarray(out)


def passo_molla(pos: float, vel: float, target: float, dt: float) -> tuple[float, float]:
    """Un passo di molla smorzata: leggero assestamento in apertura, zero rimbalzo in chiusura."""
    dt_c = min(max(float(dt), 0.0), 0.05)
    if dt_c <= 0.0:
        return pos, vel
    if target > pos:
        omega, zeta = 22.0, 0.78
    else:
        omega, zeta = 26.0, 1.0
    acc = (omega * omega) * (target - pos) - 2.0 * zeta * omega * vel
    vel_n = vel + acc * dt_c
    pos_n = pos + vel_n * dt_c
    if target <= pos and pos_n < target:
        pos_n, vel_n = target, 0.0
    if abs(target - pos_n) < 0.25 and abs(vel_n) < 1.0:
        return float(target), 0.0
    return float(pos_n), float(vel_n)


def bordo(
    stato: str,
    t: float,
    livello: float,
    larghezza: int,
    scala: float,
    *,
    altezza: int = 14,
    variante_pensa: str = "A",
    velocita: float = 1.0,
    intensita: float = 1.0,
    colori: dict | None = None,
) -> np.ndarray:
    """Disegna il bordo luminoso (h, larghezza, 4) BGRA premoltiplicato."""
    h = max(2, int(round(altezza * scala)))
    w = max(4, int(larghezza))
    if stato == "spento":
        return np.zeros((h, w, 4), dtype=np.uint8)

    pal = colori or COLORI_DEFAULT
    vel = max(0.1, float(velocita))
    inten = max(0.0, float(intensita))
    liv = float(np.clip(livello, 0.0, 1.0))

    # Sfumatura verticale esponenziale: pieno in basso (y = h-1), zero in alto (y = 0)
    y_bot = np.arange(h - 1, -1, -1, dtype=np.float32)
    v_prof = np.exp(-y_bot / max(1.0, 3.5 * scala))
    denom = max(1e-5, float(1.0 - v_prof[0]))
    v_prof = np.clip((v_prof - v_prof[0]) / denom, 0.0, 1.0)

    # Sfumatura orizzontale agli ultimi 6% di ciascun lato
    x_norm = np.linspace(0.0, 1.0, w, dtype=np.float32)
    edge = np.minimum(x_norm / 0.06, (1.0 - x_norm) / 0.06)
    edge = np.clip(edge, 0.0, 1.0)
    h_prof = 0.5 - 0.5 * np.cos(np.pi * edge)

    if stato in ("ascolto", "parla"):
        r, g, b = _hex_rgb(pal.get(stato, COLORI_DEFAULT[stato]))
        rgb = np.broadcast_to(np.array([r, g, b], dtype=np.float32), (w, 3)).copy()
        lum = np.full(w, 0.3 + 0.7 * liv, dtype=np.float32)
    elif stato == "pensa":
        c1, c2 = pal.get("pensa", COLORI_DEFAULT["pensa"])
        rgb1 = np.array(_hex_rgb(c1), dtype=np.float32)
        rgb2 = np.array(_hex_rgb(c2), dtype=np.float32)
        var = (variante_pensa or "A").upper()

        if var == "B":  # Convergenza simmetrica ai margini -> centro
            ciclo = 1.8 / vel
            fase = (t % ciclo) / ciclo
            if fase < 0.65:
                u = fase / 0.65
                e = 0.5 - 0.5 * math.cos(math.pi * u)
                c_l, c_r = 0.5 * e, 1.0 - 0.5 * e
                l_amp = 0.80
                flash = 0.0
            else:
                u = (fase - 0.65) / 0.35
                c_l = c_r = 0.5
                l_amp = 0.80 * (1.0 - u)
                flash = 0.35 * math.sin(math.pi * u)
            g_l = np.exp(-((x_norm - c_l) / 0.065) ** 2)
            g_r = np.exp(-((x_norm - c_r) / 0.065) ** 2)
            g_c = np.exp(-((x_norm - 0.5) / 0.14) ** 2)
            base = 0.22 + 0.08 * math.sin(2.0 * math.pi * fase)
            spot = np.clip(l_amp * (g_l + g_r) + flash * g_c, 0.0, 1.0)
            lum = np.clip(base + spot * 0.78, 0.0, 1.0).astype(np.float32)
            mix = (1.0 - 2.0 * np.abs(x_norm - 0.5))[:, None]
            rgb = rgb1 * (1.0 - mix) + rgb2 * mix
        elif var == "C":  # Onda continua tipo Alexa
            k = 2.0 * math.pi * (x_norm * 2.0 - t * vel * 0.65)
            wave = 0.5 + 0.5 * np.sin(k)
            lum = (0.22 + 0.68 * wave).astype(np.float32)
            mix = wave[:, None]
            rgb = rgb1 * (1.0 - mix) + rgb2 * mix
        else:  # "A": Cometa morbida (ease-in-out 1.6s + pausa 0.2s) + base che respira
            attivo = 1.6 / vel
            pausa = 0.2 / vel
            ciclo = attivo + pausa
            tau = t % ciclo
            base = 0.20 + 0.15 * (0.5 + 0.5 * math.sin(2.0 * math.pi * t * vel / 2.4))
            if tau <= attivo:
                u = tau / attivo
                ease = 0.5 - 0.5 * math.cos(math.pi * u)
                centro = -0.08 + 1.16 * ease
                head = np.exp(-((x_norm - centro) / 0.055) ** 2)
                tail = np.where(x_norm < centro, np.exp(-((centro - x_norm) / 0.15) ** 2) * 0.55, 0.0)
                fade_ends = math.sin(math.pi * u) ** 0.35
                comet = np.maximum(head, tail) * fade_ends
                mix = np.clip((x_norm - (centro - 0.16)) / 0.24, 0.0, 1.0)[:, None]
            else:
                comet = np.zeros(w, dtype=np.float32)
                mix = np.full((w, 1), 0.5, dtype=np.float32)
            lum = np.clip(base + comet * 0.75, 0.0, 1.0).astype(np.float32)
            rgb = rgb1 * (1.0 - mix) + rgb2 * mix
    else:
        r, g, b = _hex_rgb(pal.get(stato, "#FFFFFF"))
        rgb = np.broadcast_to(np.array([r, g, b], dtype=np.float32), (w, 3)).copy()
        lum = np.full(w, 0.8, dtype=np.float32)

    alpha = np.clip(v_prof[:, None] * h_prof[None, :] * lum[None, :] * inten, 0.0, 1.0)
    a_u8 = np.clip(np.rint(alpha * 255.0), 0, 255).astype(np.uint8)
    rgb_u8 = np.clip(np.rint(rgb), 0, 255).astype(np.uint16)

    out = np.empty((h, w, 4), dtype=np.uint8)
    a_u16 = a_u8.astype(np.uint16)
    out[:, :, 0] = ((rgb_u8[None, :, 2] * a_u16 + 127) // 255).astype(np.uint8)
    out[:, :, 1] = ((rgb_u8[None, :, 1] * a_u16 + 127) // 255).astype(np.uint8)
    out[:, :, 2] = ((rgb_u8[None, :, 0] * a_u16 + 127) // 255).astype(np.uint8)
    out[:, :, 3] = a_u8
    return out


@lru_cache(maxsize=64)
def _sfondo_pillola(pill_w_q: int, pill_h: int, margin: int, scala_q: int) -> Image.Image:
    """Sfondo pillola + ombra morbida in cache (3x supersampling -> LANCZOS)."""
    scala = scala_q / 100.0
    ss = 3
    w, h = pill_w_q + 2 * margin, pill_h + 2 * margin
    canvas = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    ombra = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))

    dy = int(round(2 * scala * ss))
    x0, y0 = margin * ss, margin * ss
    x1, y1 = (margin + pill_w_q) * ss - 1, (margin + pill_h) * ss - 1
    r = (pill_h * ss) // 2

    od = ImageDraw.Draw(ombra)
    od.rounded_rectangle([x0, y0 + dy, x1, y1 + dy], radius=r, fill=(0, 0, 0, int(255 * 0.35)))
    ombra = ombra.filter(ImageFilter.GaussianBlur(radius=8 * scala * ss))

    pd = ImageDraw.Draw(canvas)
    pd.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=(0x1C, 0x1C, 0x21, int(255 * 0.94)))
    pd.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=r,
        outline=(255, 255, 255, int(255 * 0.08)),
        width=max(1, int(round(1 * scala * ss))),
    )
    return Image.alpha_composite(ombra, canvas).resize((w, h), Image.Resampling.LANCZOS)


def _metriche_isola(scala: float) -> tuple[int, int, int, int, int]:
    pill_h = max(20, int(round(34 * scala)))
    margin = max(8, int(round(18 * scala)))
    pad_x = max(6, int(round(12 * scala)))
    icon_sz = max(12, int(round(18 * scala)))
    gap = max(4, int(round(8 * scala)))
    return pill_h, margin, pad_x, icon_sz, gap


def larghezza_target_isola(
    vista: VistaIsola,
    scala: float,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont | None = None,
) -> int:
    """Calcola la larghezza target della pillola (senza margine ombra)."""
    pill_h, _, pad_x, icon_sz, gap = _metriche_isola(scala)
    if vista.modo == "compatta" or not vista.testo:
        return pill_h
    f = font or carica_font(scala)
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bb = draw.textbbox((0, 0), vista.testo, font=f)
    text_w = max(0, bb[2] - bb[0])
    max_w = max(pill_h, int(round(vista.larghezza_max * scala)))
    return min(max_w, max(pill_h, pad_x + icon_sz + gap + text_w + pad_x))


def _tronca_coda(testo: str, max_w: int, draw: ImageDraw.ImageDraw, font) -> str:
    if max_w <= 0 or not testo:
        return ""
    if draw.textbbox((0, 0), testo, font=font)[2] <= max_w:
        return testo
    ell = "…"
    lo, hi = 0, len(testo)
    best = ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = ell + testo[len(testo) - mid:].lstrip()
        w = draw.textbbox((0, 0), cand, font=font)[2]
        if w <= max_w:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _disegna_icona(icona: str, colore: str, t: float, livello: float, icon_sz: int, scala: float) -> Image.Image:
    ss = 3
    s = icon_sz * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r, g, b = _hex_rgb(colore)
    cx = cy = s / 2.0

    if icona == "parla":
        rad = (3.2 + 3.8 * float(np.clip(livello, 0.0, 1.0))) * scala * ss
        d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(r, g, b, 255))
    elif icona == "pensa":
        c1, c2 = COLORI_DEFAULT["pensa"]
        r1, g1, b1 = _hex_rgb(c1)
        r2, g2, b2 = _hex_rgb(c2)
        pad = 2.5 * scala * ss
        ang = (t / 1.1) * 360.0
        n_seg = 12
        span = 220.0
        w_arc = max(2, int(round(2.4 * scala * ss)))
        for i in range(n_seg):
            f = (i + 1) / n_seg
            a0 = ang + (i / n_seg) * span
            a1 = ang + ((i + 1) / n_seg) * span + 3.0
            cr = int(r1 * (1.0 - f) + r2 * f)
            cg = int(g1 * (1.0 - f) + g2 * f)
            cb = int(b1 * (1.0 - f) + b2 * f)
            ca = int(255 * (0.15 + 0.85 * f))
            d.arc([pad, pad, s - pad, s - pad], start=a0, end=a1, fill=(cr, cg, cb, ca), width=w_arc)
    elif icona == "mic_off":
        pad = 2.5 * scala * ss
        w_ln = max(2, int(round(2.0 * scala * ss)))
        d.ellipse([pad, pad, s - pad, s - pad], outline=(r, g, b, 255), width=w_ln)
        off = 3.2 * scala * ss
        d.line([off, s - off, s - off, off], fill=(r, g, b, 255), width=w_ln)
    else:  # "punto", "conferma"
        resp = 0.5 + 0.5 * math.sin(2.0 * math.pi * t / 1.8)
        rad = (3.5 + 1.8 * resp) * scala * ss
        al = int(round(255 * (0.65 + 0.35 * resp)))
        d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(r, g, b, al))

    return img.resize((icon_sz, icon_sz), Image.Resampling.LANCZOS)


def isola(
    vista: VistaIsola,
    t: float,
    livello: float,
    scala: float,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont | None = None,
    *,
    larghezza_corrente: float | None = None,
    alpha_testo: float = 1.0,
) -> np.ndarray:
    """Disegna l'isola (h, w, 4) BGRA premoltiplicato con ombra morbida e testo nitido a 1x."""
    f = font or carica_font(scala)
    pill_h, margin, pad_x, icon_sz, gap = _metriche_isola(scala)
    target_w = larghezza_target_isola(vista, scala, f)
    pill_w = max(pill_h, int(round(larghezza_corrente))) if larghezza_corrente is not None else target_w
    pill_w_q = ((pill_w + 3) // 4) * 4 if vista.modo == "estesa" else pill_h

    scala_q = max(50, int(round(scala * 100)))
    frame = _sfondo_pillola(pill_w_q, pill_h, margin, scala_q).copy()

    icon_img = _disegna_icona(vista.icona, vista.colore, t, livello, icon_sz, scala)
    if pill_w_q <= pill_h + 2:
        ix = margin + (pill_w_q - icon_sz) // 2
    else:
        ix = margin + pad_x
    iy = margin + (pill_h - icon_sz) // 2
    frame.alpha_composite(icon_img, (ix, iy))

    a_txt = float(np.clip(alpha_testo, 0.0, 1.0))
    if vista.modo == "estesa" and vista.testo and a_txt > 0.01 and pill_w_q > pill_h + 6:
        draw = ImageDraw.Draw(frame)
        avail_w = pill_w_q - pad_x - icon_sz - gap - pad_x
        testo_vis = _tronca_coda(vista.testo, avail_w, draw, f)
        if testo_vis:
            bb = draw.textbbox((0, 0), testo_vis, font=f)
            tx = margin + pad_x + icon_sz + gap
            ty = margin + (pill_h - (bb[3] - bb[1])) // 2 - bb[1]
            draw.text((tx, ty), testo_vis, font=f, fill=(242, 244, 248, int(round(255 * a_txt))))

    return _rgba_a_bgra_premoltiplicato(np.asarray(frame, dtype=np.uint8))
