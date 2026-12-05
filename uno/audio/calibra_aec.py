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


def calcola_blocco_vad(frames: list[np.ndarray]) -> np.ndarray | None:
    """Combina gli ultimi 4 frame da 10 ms (640 campioni) in 1 blocco Silero da 512 campioni float32."""
    if len(frames) < 4:
        return None
    blk = np.concatenate(frames[-4:])[:512].astype(np.float32) / 32768.0
    return blk if len(blk) == 512 else None


def _segnale_tipo_parlato(durata_s: float = 1.2) -> np.ndarray:
    """Genera rumore modulato in banda vocale @ 24 kHz int16 per stimolare il filtro AEC."""
    n = int(config.EDGE_SAMPLE_RATE * durata_s)
    t = np.arange(n, dtype=np.float32) / config.EDGE_SAMPLE_RATE
    rng = np.random.default_rng(42)
    rumore = rng.normal(0.0, 1.0, n).astype(np.float32)
    # Media mobile leggera per concentrare energia sotto ~4 kHz + inviluppo sillabico a 4 Hz
    kernel = np.ones(5, dtype=np.float32) / 5.0
    banda = np.convolve(rumore, kernel, mode="same")
    inviluppo = 0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t)
    sig = banda * inviluppo * 0.25 * 32767.0
    return np.clip(sig, -32768, 32767).astype(np.int16)


def main():
    if not aec.enabled:
        print("AEC non attivo (livekit non disponibile o AEC_ENABLED=False).")
        return

    vad.start_audio_stream()
    tts.start_worker()
    offsets = [-40, -20, 0, 20, 40, 60, 80, 100]
    results = []
    old_offset = config.AEC_DELAY_OFFSET_MS
    sig_int16 = _segnale_tipo_parlato(1.2)
    try:
        print("Calibrazione AEC in corso: resta in silenzio per ~15 secondi...")
        for off in offsets:
            aec.reset()
            vad._prebuffer.clear()
            config.AEC_DELAY_OFFSET_MS = off
            tts._ring_buffer.write(sig_int16)

            frames = []
            vad_hits = 0
            t0 = time.monotonic()
            vad._vad_reset()
            while (time.monotonic() - t0) < 1.0:
                if not vad._prebuffer:
                    time.sleep(0.01)
                    continue
                frames.append(vad._prebuffer[-1].copy())
                blk = calcola_blocco_vad(frames)
                if blk is not None and vad._vad_score(blk) >= config.BARGE_IN_VAD_THRESHOLD:
                    vad_hits += 1
                time.sleep(0.01)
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
