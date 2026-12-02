"""Utility standalone di calibrazione AEC su Windows:
riproduce una frase di test sugli altoparlanti e misura dBFS residuo + falsi positivi Silero VAD
al variare di AEC_DELAY_OFFSET_MS.

Uso: uv run python -m uno.audio.calibra_aec
"""
import time

import numpy as np

from .. import config
from . import tts, vad
from .aec import aec


def _dbfs(x: np.ndarray) -> float:
    if len(x) == 0:
        return -120.0
    rms = float(np.sqrt(np.mean((x.astype(np.float32) / 32768.0) ** 2)))
    return float(20.0 * np.log10(max(rms, 1e-6)))


def main():
    if not aec.enabled:
        print("AEC non attivo (livekit non disponibile o AEC_ENABLED=False).")
        return

    vad.start_audio_stream()
    tts.start_worker()
    offsets = [-40, -20, 0, 20, 40, 60, 80, 100]
    results = []
    old_offset = config.AEC_DELAY_OFFSET_MS
    try:
        print("Calibrazione AEC in corso: resta in silenzio per ~15 secondi...")
        for off in offsets:
            config.AEC_DELAY_OFFSET_MS = off
            # Genera un tono modulato tipo parlato @ 24 kHz (1.2 s) nel ring buffer TTS.
            t = np.arange(int(config.EDGE_SAMPLE_RATE * 1.2), dtype=np.float32) / config.EDGE_SAMPLE_RATE
            sig = (0.35 * np.sin(2 * np.pi * 220 * t) + 0.2 * np.sin(2 * np.pi * 440 * t)) * 32767.0
            tts._ring_buffer.write(sig.astype(np.int16))

            # Svuota eventuali frame vecchi e cattura 1.0 s di residuo post-AEC.
            while not tts._ring_buffer.available():
                time.sleep(0.01)
            frames = []
            vad_hits = 0
            t0 = time.monotonic()
            vad._vad_reset()
            while (time.monotonic() - t0) < 1.0:
                if not vad._prebuffer:
                    time.sleep(0.01)
                    continue
                frames.append(vad._prebuffer[-1].copy())
                if len(frames) >= 3:
                    blk = np.concatenate(frames[-3:])[:512].astype(np.float32) / 32768.0
                    if len(blk) == 512 and vad._vad_score(blk) >= config.BARGE_IN_VAD_THRESHOLD:
                        vad_hits += 1
                time.sleep(0.02)
            tts.drain_pending()
            residuo = np.concatenate(frames) if frames else np.zeros(160, dtype=np.int16)
            db = _dbfs(residuo)
            results.append((vad_hits, db, off))
            print(f"  offset={off:+4d} ms -> residuo={db:6.1f} dBFS, falsi_VAD={vad_hits}")

        best = min(results)
        print(f"\nValore consigliato in uno/config.py: AEC_DELAY_OFFSET_MS = {best[2]}")
    finally:
        config.AEC_DELAY_OFFSET_MS = old_offset
        tts.stop_worker()
        vad.stop_audio_stream()


if __name__ == "__main__":
    main()
