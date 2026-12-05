"""Genera esempi sintetici con le voci italiane di Edge TTS, gia' a 16 kHz mono (formato openWakeWord).

Uso (dalla cartella del progetto):
    uv run --no-sync python training_wakeword/genera_tts.py positive
    uv run --no-sync python training_wakeword/genera_tts.py negative

Escono in training_wakeword/positivi_tts/ e training_wakeword/negativi_tts/.
Ogni frase x 4 voci x 5 velocita' x 3 intonazioni = 60 file per frase.
"""
import asyncio
import os
import sys
import wave

import edge_tts
import miniaudio
import numpy as np

QUI = os.path.dirname(os.path.abspath(__file__))
VOCI = ["it-IT-DiegoNeural", "it-IT-ElsaNeural", "it-IT-IsabellaNeural", "it-IT-GiuseppeMultilingualNeural"]
VELOCITA = ["-20%", "-10%", "+0%", "+10%", "+20%"]
INTONAZIONI = ["-15Hz", "+0Hz", "+15Hz"]


async def _mp3(testo, voce, rate, pitch):
    b = b""
    async for ch in edge_tts.Communicate(testo, voce, rate=rate, pitch=pitch).stream():
        if ch["type"] == "audio":
            b += ch["data"]
    return b


def salva(testo, voce, rate, pitch, percorso):
    for _ in range(3):
        try:
            mp3 = asyncio.run(_mp3(testo, voce, rate, pitch))
            break
        except Exception:
            mp3 = None
    if not mp3:
        print("  saltato:", testo, voce, rate, pitch)
        return
    pcm = np.array(miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
                                    sample_rate=16000).samples, dtype=np.int16)
    voce_idx = np.where(np.abs(pcm) > 300)[0]
    if len(voce_idx):  # toglie il silenzio di contorno, lascia 0,1 s per parte
        pcm = pcm[max(0, voce_idx[0] - 1600):voce_idx[-1] + 1600]
    with wave.open(percorso, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm.tobytes())


def main():
    tipo = sys.argv[1] if len(sys.argv) > 1 else "positive"
    frasi = [r.strip() for r in open(os.path.join(QUI, f"frasi_{tipo}.txt"), encoding="utf-8") if r.strip()]
    out = os.path.join(QUI, "positivi_tts" if tipo == "positive" else "negativi_tts")
    os.makedirs(out, exist_ok=True)
    n = 0
    for i, frase in enumerate(frasi):
        for voce in VOCI:
            for rate in VELOCITA:
                for pitch in INTONAZIONI:
                    nome = f"{i:03d}_{voce[6:10]}_{rate}_{pitch}.wav".replace("%", "p").replace("+", "piu").replace("-", "meno")
                    p = os.path.join(out, nome)
                    if not os.path.exists(p):
                        salva(frase, voce, rate, pitch, p)
                    n += 1
        print(f"{i + 1}/{len(frasi)} {frase!r}")
    print(f"Fatto: {n} file in {out}")


if __name__ == "__main__":
    main()
