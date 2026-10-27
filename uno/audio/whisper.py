"""Trascrizione vocale via Whisper su Groq: converte l'audio in WAV e
restituisce il testo riconosciuto, o None in caso di errore."""
import io
import re
import wave

from .. import config
from ..logging_setup import logger
from ..providers import groq
from .pcm import to_pcm16


def _to_wav_bytes(audio_array, sample_rate=config.SAMPLE_RATE):
    """float32 mono -> buffer WAV in memoria (mai su disco), pronto per l'upload."""
    pcm16 = to_pcm16(audio_array)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    buf.seek(0)
    return buf


# Frasi che Whisper inventa su audio quasi muto o solo rumore (eredita' dei
# sottotitoli di YouTube su cui e' addestrato). Visto il 27/10/2026 dal
# telefono: "Grazie." e "Grazie a tutti." senza che si dicesse nulla.
_FANTASMI = {"grazie", "grazie a tutti", "grazie mille", "grazie per la visione", "grazie per l'attenzione",
             "grazie per aver guardato", "sottotitoli creati dalla comunità amaraorg",
             "sottotitoli e revisione a cura di qtss", "sottotitoli a cura di qtss", "e poi", "ok"}


def _fantasma(testo):
    """True se la trascrizione e' per intero una frase fantasma nota."""
    return re.sub(r"[^\w' ]", "", testo.lower()).strip() in _FANTASMI


def transcribe_audio(audio_array):
    """Invia l'audio a Whisper (Groq) e ritorna il testo, None se vuoto o in errore."""
    if len(audio_array) == 0:
        return None
    return transcribe_file(("audio.wav", _to_wav_bytes(audio_array), "audio/wav"))


def transcribe_file(file):
    """Come transcribe_audio, ma da un file gia' codificato (nome, dati, mime):
    Whisper accetta direttamente webm/ogg/mp4 registrati dal browser."""
    try:
        result = groq.audio.transcriptions.create(
            model=config.GROQ_WHISPER_MODEL,
            file=file,
            language="it",
        )
        testo = (result.text or "").strip()
        if _fantasma(testo):
            logger.info(f"Trascrizione scartata, frase fantasma di Whisper: {testo!r}")
            return None
        return testo or None
    except Exception as e:
        logger.error(f"Errore trascrizione Whisper (Groq): {e}", exc_info=True)
        return None
