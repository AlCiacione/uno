import sys, os, glob, wave, time
import numpy as np
root = sys.argv[1]; model = sys.argv[2]
sys.path.insert(0, root)
from uno.audio.wakeword import WakeWordDetector

det = WakeWordDetector(model_path=model, models_dir=os.path.join(root, "uno", "audio", "models"), threshold=2.0)
assert det.available

def load(p):
    with wave.open(p) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, p
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)

def scores(a):
    det.reset(); out = []
    for i in range(0, len(a) - 1279, 1280):
        out.append(det._score_block_80ms(a[i:i+1280]))
    return np.array(out)

rng = np.random.default_rng(0)
def clip_max(p):
    a = load(p)
    pad = (rng.normal(0, 30, 16000*3)).astype(np.int16)
    return scores(np.concatenate([pad, a, pad[:16000]])).max()

T = [0.1, 0.2, 0.3, 0.35, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]
res = {}
for d in ["positivi_miei", "positivi_tts", "negativi_miei", "negativi_tts"]:
    fs = sorted(glob.glob(os.path.join(root, "training_wakeword", d, "*.wav")))
    m = np.array([clip_max(f) for f in fs]); res[d] = (fs, m)
    print(f"\n{d} ({len(fs)} clip)  mediana max={np.median(m):.3f}")
    print("  " + "  ".join(f"{t:.2f}:{(m>=t).mean()*100:5.1f}%" for t in T))

for d in ["positivi_miei", "negativi_miei", "negativi_tts"]:
    fs, m = res[d]
    key = (lambda i: m[i]) if d.startswith("neg") else (lambda i: -m[i])
    worst = sorted(range(len(fs)), key=key, reverse=True)[:5]
    print(f"peggiori {d}: " + ", ".join(f"{os.path.basename(fs[i])}={m[i]:.2f}" for i in worst))

def triggers(s, t, cooldown_blocks=25):
    n, last = 0, -999
    for i, v in enumerate(s):
        if v >= t and i - last >= cooldown_blocks:
            n += 1; last = i
    return n

print("\nRegistrazioni intere (attivazioni con cooldown 2 s):")
for p in sorted(glob.glob(os.path.join(root, "training_wakeword", "registrazioni_intere", "*.wav"))):
    a = load(p); s = scores(a); dur = len(a)/16000/60
    print(f"  {os.path.basename(p)} {dur:.1f} min  " + "  ".join(f"{t}:{triggers(s,t)}" for t in [0.2,0.35,0.5,0.7,0.9]))
