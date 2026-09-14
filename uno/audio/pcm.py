"""Utility di conversione audio tra float32 e PCM int16."""
import numpy as np


def to_pcm16(samples):
    """float32 in [-1, 1] -> PCM int16, con clipping di sicurezza."""
    return np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
