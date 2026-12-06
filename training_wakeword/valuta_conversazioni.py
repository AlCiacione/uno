"""Punteggi continui (blocchi 80 ms) di uno o piu' modelli su WAV lunghi, in parallelo a pezzi."""
import sys, os, wave
import numpy as np
from multiprocessing import Pool

ROOT = sys.argv[1]
sys.path.insert(0, ROOT)
MODELS_DIR = os.path.join(ROOT, "uno", "audio", "models")
PEZZO = 1280 * 12 * 60 * 5      # ~5 min
WARM = 1280 * 40                 # 3,2 s di riscaldamento sovrapposto
_d = None


def init(model):
    global _d
    from uno.audio.wakeword import WakeWordDetector
    _d = WakeWordDetector(model_path=model, models_dir=MODELS_DIR, threshold=2.0)


def lavora(arg):
    path, start = arg
    with wave.open(path) as w:
        s0 = max(0, start - WARM)
        w.setpos(s0)
        a = np.frombuffer(w.readframes(start - s0 + PEZZO), np.int16)
    _d.reset()
    out = [_d._score_block_80ms(a[i:i + 1280]) for i in range(0, len(a) - 1279, 1280)]
    return np.array(out[(start - s0) // 1280:], np.float32)


def punteggi(model, path):
    with wave.open(path) as w:
        n = w.getnframes()
    with Pool(os.cpu_count(), initializer=init, initargs=(model,)) as p:
        return np.concatenate(p.map(lavora, [(path, s) for s in range(0, n, PEZZO)]))


def avvii(s, t, cool=25):
    idx, last = [], -999
    for i in np.flatnonzero(s >= t):
        if i - last >= cool:
            idx.append(i); last = i
    return idx


if __name__ == "__main__":
    out_dir = sys.argv[2]
    wavs = sys.argv[3:]
    for nome in ["ehi_uno.onnx", "ehi_uno_riserva.onnx"]:
        tot_ore, conti = 0, {}
        for w in wavs:
            f = os.path.join(out_dir, f"{nome}_{os.path.basename(w)}.npy")
            if os.path.exists(f):
                s = np.load(f)
            else:
                s = punteggi(os.path.join(MODELS_DIR, nome), w)
                np.save(f, s)
            ore = len(s) * 0.08 / 3600; tot_ore += ore
            print(f"  {nome:22s} {os.path.basename(w):32s} {ore:4.2f} h  a 0,7: {len(avvii(s, 0.7)):3d}  a 0,9: {len(avvii(s, 0.9)):3d}", flush=True)
            for t in (0.5, 0.7, 0.8, 0.9, 0.95):
                conti[t] = conti.get(t, 0) + len(avvii(s, t))
        print(f"{nome} su {tot_ore:.2f} h: " + "  ".join(f"{t}: {c} ({c / tot_ore:.1f}/h)" for t, c in conti.items()), flush=True)
