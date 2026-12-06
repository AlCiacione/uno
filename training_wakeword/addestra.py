"""Addestra in locale il classificatore "ehi uno" (formato openWakeWord), senza Colab ne' WSL.

Le impronte (embedding) si calcolano con gli STESSI modelli melspectrogram/embedding che UNO usa
in esecuzione, blocco per blocco come fa uno/audio/wakeword.py: quello che il modello vede in
addestramento e' identico a quello che vedra' acceso.

Uso (dalla cartella del progetto):
    uv run --no-sync --with torch --with onnx python training_wakeword/addestra.py

Dati usati (cartelle di training_wakeword/):
    positivi_miei, positivi_tts      -> "ehi uno" (20% delle tue registrazioni tenuto da parte per il voto)
    negativi_miei, negativi_tts      -> frasi simili che non devono attivarlo
    dati_generici/acav_parziale.npy  -> (facoltativo) impronte di parlato e suoni generici in inglese
    dati_generici/validation_set_features.npy -> (facoltativo) ~11 h per contare i falsi avvii

Esce training_wakeword/ehi_uno.onnx (ingresso [1,16,96], come hey_jarvis_v0.1.onnx).
"""
import glob
import os
import sys
import time
import wave

import numpy as np

QUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(QUI))
from uno.audio.wakeword import WakeWordDetector  # noqa: E402

SR = 16000
BLOCCO = 1280                 # 80 ms, come in esecuzione
COPIE_POSITIVI = 8            # versioni aumentate di ogni positivo
COPIE_NEGATIVI = 2
rng = np.random.default_rng(42)


def leggi(p):
    with wave.open(p) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)


def cartella(nome):
    return sorted(glob.glob(os.path.join(QUI, nome, "*.wav")))


# --- impronte identiche a quelle di UNO acceso ------------------------------------------------
class Impronte(WakeWordDetector):
    def finestre(self, audio):
        """Per ogni blocco da 80 ms, la finestra [16, 96] che il classificatore vedrebbe (None se non pronta)."""
        self.reset()
        out = []
        x = np.clip(audio, -32768, 32767).astype(np.int16)
        for i in range(0, len(x) - BLOCCO + 1, BLOCCO):
            blk = x[i:i + BLOCCO].astype(np.float32).reshape(1, -1)
            mel = np.squeeze(self._mel_sess.run(None, {self._mel_in: blk})[0]) / 10.0 + 2.0
            for row in (mel if mel.ndim > 1 else [mel]):
                self._mel_buf.append(row)
            if len(self._mel_buf) < 76:
                out.append(None); continue
            emb = self._emb_sess.run(None, {self._emb_in: np.array(self._mel_buf, np.float32)[None, :, :, None]})[0]
            self._emb_buf.append(np.squeeze(emb))
            out.append(np.array(self._emb_buf, np.float32) if len(self._emb_buf) == 16 else None)
        return out


# --- aumento dei dati: volume, rumore, riverbero, voce di sottofondo ---------------------------
def riverbero(x):
    rt60 = rng.uniform(0.15, 0.7)
    n = int(SR * rt60)
    rir = rng.normal(0, 1, n) * np.exp(-6.9 * np.arange(n) / n)
    rir[0] = 1.0
    y = np.convolve(x, rir / np.abs(rir).sum() * rng.uniform(2, 5))[:len(x)]
    return y * (np.std(x) / (np.std(y) + 1e-6))


def rumore_rosa(n):
    f = np.fft.rfft(rng.normal(0, 1, n))
    f /= np.sqrt(np.arange(1, len(f) + 1))
    r = np.fft.irfft(f, n)
    return r / (np.std(r) + 1e-9)


def aumenta(x, sottofondo):
    if rng.random() < 0.5:
        x = riverbero(x)
    x = x * 10 ** (rng.uniform(-12, 8) / 20)
    pot = np.std(x) + 1e-6
    if rng.random() < 0.7:
        snr = rng.uniform(5, 30)
        x = x + (rumore_rosa(len(x)) if rng.random() < 0.6 else rng.normal(0, 1, len(x))) * pot / 10 ** (snr / 20)
    if sottofondo and rng.random() < 0.3:  # qualcuno che parla piano in sottofondo
        s = leggi(sottofondo[rng.integers(len(sottofondo))])
        s = np.resize(s, len(x))
        x = x + s / (np.std(s) + 1e-6) * pot / 10 ** (rng.uniform(10, 25) / 20)
    return x


def con_contesto(clip, prima_s=1.8, dopo_s=0.4):
    """Mette la clip in un contesto di rumore leggero: la parola finisce verso la fine della finestra."""
    prima = int(SR * prima_s) + int(rng.integers(0, BLOCCO))
    dopo = int(SR * dopo_s)
    fondo = rng.normal(0, rng.uniform(3, 30), prima + len(clip) + dopo)
    fondo[prima:prima + len(clip)] += clip
    return fondo, (prima + len(clip)) / SR


def finestre_positive(imp, clip):
    audio, fine = con_contesto(clip)
    fin = imp.finestre(audio)
    # finestre che terminano da 0 a 3 blocchi dopo la fine della parola (come le etichette di openWakeWord)
    idx = [i for i in range(len(fin)) if fin[i] is not None and 0 <= (i + 1) * BLOCCO / SR - fine <= 0.30]
    return [fin[i] for i in idx]


def finestre_negative(imp, clip):
    audio, _ = con_contesto(clip, prima_s=1.4, dopo_s=0.6)
    return [f for f in imp.finestre(audio) if f is not None]


# --- lavoro in parallelo: ogni processo ha i suoi modelli ONNX e legge le clip da disco ----------
_imp = None
_sottofondo = None


def _avvia_processo(sottofondo):
    global _imp, _sottofondo
    _imp, _sottofondo = Impronte(), sottofondo


def _impronte_clip(lavoro):
    """lavoro = (percorso, tipo, copie, seme); tipo: 'pos', 'neg' o 'voto'. Torna un array [n, 16, 96]."""
    global rng
    percorso, tipo, copie, seme = lavoro
    rng = np.random.default_rng(seme)  # ogni clip ha il suo seme: stesso risultato con qualsiasi numero di processi
    clip = leggi(percorso)
    w = []
    if tipo == "voto":
        w = [f for f in _imp.finestre(con_contesto(clip)[0]) if f is not None]
    for c in range(copie):
        if tipo == "pos":
            w += finestre_positive(_imp, clip if c == 0 else aumenta(clip, _sottofondo))
        elif tipo == "neg":
            w += finestre_negative(_imp, clip if c == 0 else aumenta(clip, None))
    return np.array(w, np.float32).reshape(-1, 16, 96)


def main():
    from multiprocessing import Pool

    t0 = time.time()
    if not Impronte().available:
        sys.exit("Modelli melspectrogram/embedding di UNO non trovati.")
    pos_miei, pos_tts = cartella("positivi_miei"), cartella("positivi_tts")
    neg_miei, neg_tts = cartella("negativi_miei"), cartella("negativi_tts")
    print(f"positivi: {len(pos_miei)} tuoi + {len(pos_tts)} sintetici; negativi: {len(neg_miei)} tuoi + {len(neg_tts)} sintetici")
    rng.shuffle(pos_miei)
    n_voto = max(10, len(pos_miei) // 5)
    voto_pos, pos_miei = pos_miei[:n_voto], pos_miei[n_voto:]

    lavori = (
        [(p, "pos", COPIE_POSITIVI * 2, 0) for p in pos_miei]  # la tua voce pesa il doppio
        + [(p, "pos", COPIE_POSITIVI, 0) for p in pos_tts]
        + [(p, "neg", COPIE_NEGATIVI, 0) for p in neg_miei + neg_tts]
        + [(p, "voto", 0, 0) for p in voto_pos + neg_miei[:200]]
    )
    semi = rng.integers(0, 2**32, len(lavori))
    lavori = [(p, t, c, int(s)) for (p, t, c, _), s in zip(lavori, semi)]
    n_proc = os.cpu_count() or 1
    print(f"calcolo impronte su {n_proc} processi...", flush=True)
    risultati = []
    with Pool(n_proc, initializer=_avvia_processo, initargs=(neg_miei + neg_tts,)) as pool:
        for k, r in enumerate(pool.imap(_impronte_clip, lavori, chunksize=4)):
            risultati.append(r)
            if k % 300 == 0:
                print(f"  impronte {k}/{len(lavori)} ({time.time() - t0:.0f}s)", flush=True)

    X, y, finestre_voto = [], [], []
    for (_, tipo, _, _), r in zip(lavori, risultati):
        if tipo == "voto":
            finestre_voto.append(r)
        else:
            X.append(r); y.append(np.full(len(r), 1.0 if tipo == "pos" else 0.0, np.float32))
    X = np.concatenate(X); y = np.concatenate(y)
    generici = os.path.join(QUI, "dati_generici", "acav_parziale.npy")
    if os.path.exists(generici):
        g = np.load(generici, mmap_mode="r").astype(np.float32)
        X = np.concatenate([X, g]); y = np.concatenate([y, np.zeros(len(g), np.float32)])
        print(f"  + {len(g)} finestre generiche (ACAV)")
    else:
        print("  (senza dati generici: piu' falsi avvii su suoni e parlato qualsiasi)")
    print(f"finestre: {int(y.sum())} positive, {int((1 - y).sum())} negative ({time.time() - t0:.0f}s)")

    import torch
    from torch import nn
    disp = "cuda" if torch.cuda.is_available() else "cpu"
    modello = nn.Sequential(nn.Flatten(), nn.Linear(16 * 96, 64), nn.LayerNorm(64), nn.ReLU(),
                            nn.Linear(64, 64), nn.LayerNorm(64), nn.ReLU(), nn.Linear(64, 1), nn.Sigmoid()).to(disp)
    ott = torch.optim.Adam(modello.parameters(), lr=1e-3)
    Xt, yt = torch.from_numpy(X), torch.from_numpy(y)
    peso_neg = 3.0  # un falso avvio costa piu' di un "ehi uno" perso
    n = len(Xt)
    for epoca in range(12):
        perm = torch.randperm(n); tot = 0.0
        modello.train()
        for i in range(0, n, 1024):
            b = perm[i:i + 1024]
            xb, yb = Xt[b].to(disp), yt[b].to(disp)
            p = modello(xb).squeeze(1).clamp(1e-6, 1 - 1e-6)
            loss = -(yb * torch.log(p) + peso_neg * (1 - yb) * torch.log(1 - p)).mean()
            ott.zero_grad(); loss.backward(); ott.step(); tot += float(loss) * len(b)
        print(f"  epoca {epoca + 1}: perdita {tot / n:.4f}", flush=True)

    # --- voto: tue registrazioni mai viste, e falsi avvii ----------------------------------
    modello.eval().cpu()

    def punteggio_max(f):
        if not len(f):
            return 0.0
        with torch.no_grad():
            return float(modello(torch.from_numpy(f)).max())

    voti = [punteggio_max(f) for f in finestre_voto[:len(voto_pos)]]
    neg_voto = [punteggio_max(f) for f in finestre_voto[len(voto_pos):]]
    val = os.path.join(QUI, "dati_generici", "validation_set_features.npy")
    ore, pv = 0, None
    if os.path.exists(val):
        v = np.load(val).astype(np.float32)
        with torch.no_grad():
            pv = np.concatenate([modello(torch.from_numpy(v[i:i + 4096])).numpy().ravel() for i in range(0, len(v), 4096)])
        ore = len(v) * 0.08 / 3600
    print(f"\nVOTO su {len(voti)} tue registrazioni mai viste e {len(neg_voto)} tuoi negativi:")
    for s in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
        riga = f"  soglia {s}: riconosciuti {sum(v >= s for v in voti)}/{len(voti)}, negativi tuoi scattati {sum(v >= s for v in neg_voto)}/{len(neg_voto)}"
        if pv is not None:
            # finestre consecutive sopra soglia contano come un solo avvio
            sopra = pv >= s
            avvii = int(np.sum(sopra[1:] & ~sopra[:-1]) + sopra[0])
            riga += f", falsi avvii su {ore:.1f} h generiche: {avvii} ({avvii / ore:.2f}/ora)"
        print(riga)

    out = os.path.join(QUI, "ehi_uno.onnx")
    torch.onnx.export(modello, torch.zeros(1, 16, 96), out, input_names=["input"], output_names=["output"],
                      opset_version=13, dynamic_axes={"input": {0: "batch"}, "output": {0: "batch"}}, dynamo=False)
    print(f"\nSalvato {out} in {time.time() - t0:.0f}s. Non e' ancora collegato a UNO.")


if __name__ == "__main__":
    main()
