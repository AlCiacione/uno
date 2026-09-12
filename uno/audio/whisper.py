import io
import wave

import numpy as np

from .. import config
from ..logging_setup import logger
from ..providers import groq


def _to_wav_bytes(audio_array, sample_rate=config.SAMPLE_RATE):
    pcm16 = np.clip(audio_array * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    buf.seek(0)
    return buf


def transcribe_audio(audio_array):
    if len(audio_array) == 0:
        return None
    try:
        result = groq.audio.transcriptions.create(
            model=config.GROQ_WHISPER_MODEL,
            file=("audio.wav", _to_wav_bytes(audio_array), "audio/wav"),
            language="it",
        )
        return (result.text or "").strip() or None
    except Exception as e:
        logger.error(f"Errore trascrizione Whisper (Groq): {e}", exc_info=True)
        return None
