"""Registrazione continua: ripeti la frase quante volte vuoi, con le pause che vuoi; alla fine lo
script ritaglia ogni ripetizione con il rilevatore di voce di UNO (Silero) e salva un WAV 16 kHz
mono per ciascuna. L'audio resta sul PC.

Uso (dalla cartella del progetto, con UNO chiuso):
    uv run --no-sync python training_wakeword/registra.py positivi
    uv run --no-sync python training_wakeword/registra.py negativi

Invio per iniziare, Invio per fermare. Fra una ripetizione e l'altra lascia almeno 1 secondo di
silenzio; puoi spostarti, cambiare distanza o volume: le pause lunghe vengono scartate.
Registra in una stanza tranquilla: musica, TV e riverbero li aggiunge il notebook in addestramento.
Se c'e' altra voce in sottofondo (TV, persone) finisce nei ritagli: evita.
"""
import os
import queue
import sys
import threading
import time
import wave

import numpy as np
import onnxruntime as ort
import sounddevice as sd

QUI = os.path.dirname(os.path.abspath(__file__))
SILERO = os.path.join(os.path.dirname(QUI), "uno", "audio", "silero_vad.onnx")
SR = 16000
MIN_S, MAX_S = 0.35, 2.5      # durata accettata di una ripetizione
# Silenzio che separa due ripetizioni. Piu' corto, un "ehi... uno" detto con una pausa verrebbe
# spezzato e "uno" da solo finirebbe tra i positivi. Fra una ripetizione e l'altra lascia almeno 1 s.
PAUSA_S = 0.7
MARGINE = int(0.15 * SR)      # audio lasciato prima e dopo ogni ritaglio


def probabilita_voce(audio):
    """Probabilita' di parlato per blocchi da 512 campioni (32 ms), con Silero VAD."""
    opts = ort.SessionOptions(); opts.intra_op_num_threads = 1
    s = ort.InferenceSession(SILERO, opts, providers=["CPUExecutionProvider"])
    stato = np.zeros((2, 1, 128), np.float32); ctx = np.zeros((1, 64), np.float32)
    sr = np.array(SR, np.int64); x = audio.astype(np.float32) / 32768.0; out = []
    for i in range(0, len(x) - 512, 512):
        inp = np.concatenate([ctx, x[i:i + 512].reshape(1, -1)], axis=1)
        p, stato = s.run(None, {"input": inp, "state": stato, "sr": sr})
        ctx = inp[:, -64:]; out.append(float(p[0, 0]))
    return np.array(out)


def ritaglia(audio):
    p = probabilita_voce(audio) > 0.5
    blocchi_pausa = int(PAUSA_S * SR / 512)
    segmenti, inizio, zitto = [], None, 0
    ultimo = 0
    for i, v in enumerate(p):
        if v:
            ultimo = i
        if v:
            inizio = i if inizio is None else inizio
            zitto = 0
        elif inizio is not None:
            zitto += 1
            if zitto > blocchi_pausa:
                segmenti.append((inizio, i - zitto)); inizio, zitto = None, 0
    if inizio is not None:
        segmenti.append((inizio, ultimo))  # fermato mentre parlavi o subito dopo: fine all'ultima voce
    tenuti, scartati = [], 0
    for a, b in segmenti:
        durata = (b - a + 1) * 512 / SR
        if MIN_S <= durata <= MAX_S:
            tenuti.append(audio[max(0, a * 512 - MARGINE):min(len(audio), (b + 1) * 512 + MARGINE)])
        else:
            scartati += 1
    return tenuti, scartati


def salva(pcm, percorso):
    with wave.open(percorso, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.astype(np.int16).tobytes())


def main():
    tipo = sys.argv[1] if len(sys.argv) > 1 else "positivi"
    out = os.path.join(QUI, f"{tipo}_miei")
    grezzi = os.path.join(QUI, "registrazioni_intere")
    os.makedirs(out, exist_ok=True); os.makedirs(grezzi, exist_ok=True)
    cosa = "'ehi uno' e varianti" if tipo == "positivi" else "le frasi di frasi_negative.txt"
    input(f"Ripeterai {cosa}. Premi Invio per iniziare...")
    q, blocchi, fine = queue.Queue(), [], threading.Event()
    threading.Thread(target=lambda: (input(), fine.set()), daemon=True).start()
    with sd.InputStream(samplerate=SR, channels=1, dtype="int16", callback=lambda d, *a: q.put(d.copy())):
        t0 = time.time()
        print("REGISTRO. Fra una ripetizione e l'altra almeno 1 secondo di silenzio. Invio per fermare.")
        while not fine.is_set():
            try:
                blocchi.append(q.get(timeout=0.2))
            except queue.Empty:
                pass
            print(f"\r  {time.time() - t0:5.0f} s", end="", flush=True)
    audio = np.concatenate(blocchi).reshape(-1) if blocchi else np.zeros(0, np.int16)
    marca = time.strftime("%Y%m%d_%H%M%S")
    salva(audio, os.path.join(grezzi, f"{tipo}_{marca}.wav"))  # copia intera, per sicurezza
    tenuti, scartati = ritaglia(audio)
    for i, seg in enumerate(tenuti):
        salva(seg, os.path.join(out, f"{tipo}_{marca}_{i:03d}.wav"))
    print(f"\n{len(tenuti)} ripetizioni salvate in {out} ({scartati} pezzi scartati perche' troppo corti o lunghi).")
    print(f"Totale nella cartella: {len(os.listdir(out))}. Ascoltane qualcuna e cancella quelle venute male.")


if __name__ == "__main__":
    main()
