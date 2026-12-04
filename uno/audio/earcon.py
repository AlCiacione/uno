"""Suoni brevi di interfaccia generati con numpy: niente file, niente attese."""
import numpy as np

from .. import config
from ..core import state
from ..logging_setup import logger
from . import tts
from .pcm import to_pcm16

_SR = config.EDGE_SAMPLE_RATE


def _tone(f0, f1, ms, vol=1.0):
    """Sweep da f0 a f1 Hz con attacco/rilascio di 8 ms (niente click)."""
    t = np.arange(int(_SR * ms / 1000)) / _SR
    phase = 2 * np.pi * np.cumsum(np.linspace(f0, f1, len(t))) / _SR
    env = np.minimum(1.0, np.minimum(t, t[-1] - t) / 0.008)
    return (np.sin(phase) * env * vol).astype(np.float32)


def _pause(ms):
    """Silenzio di 'ms' millisecondi, per spaziare i toni in un earcon composto."""
    return np.zeros(int(_SR * ms / 1000), dtype=np.float32)


_SOUNDS = {
    "avvio": np.concatenate([_tone(660, 660, 70), _tone(990, 990, 110)]),
    "ascolto": _tone(900, 1500, 90),
    "barge": _tone(700, 350, 90),
    "tool": _tone(1500, 1500, 30, 0.6),
    "conferma": np.concatenate([_tone(800, 800, 80), _pause(40), _tone(800, 800, 80)]),
    "promemoria": np.concatenate([_tone(880, 880, 90), _tone(1175, 1175, 90), _tone(1320, 1320, 160)]),
}


def play(name):
    """Non bloccante: riproduce tramite il ring buffer TTS condiviso (cancellato da AEC)."""
    if state.muted:
        return
    try:
        tts.play_raw_24k(to_pcm16(_SOUNDS[name] * config.EARCON_VOLUME))
    except Exception as e:  # un suono mancato non deve mai rompere il ciclo
        logger.debug(f"Earcon '{name}' fallito: {e}")
