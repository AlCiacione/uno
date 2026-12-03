"""Cancellazione dell'eco WebRTC (livekit.rtc.AudioProcessingModule) su frame da 10 ms."""
import threading

import numpy as np

from .. import config
from ..logging_setup import logger

_POS_24_TO_16 = np.linspace(0.0, 238.5, 160, dtype=np.float32)


def resample_24k_to_16k(frame_240: np.ndarray) -> np.ndarray:
    """Ricampiona un frame da 10 ms @ 24 kHz (240 campioni) a 16 kHz (160 campioni) int16."""
    arr = np.asarray(frame_240, dtype=np.float32).reshape(-1)
    if len(arr) != 240:
        if len(arr) == 0:
            return np.zeros(160, dtype=np.int16)
        xp = np.linspace(0.0, len(arr) - 1, len(arr), dtype=np.float32)
        x = np.linspace(0.0, len(arr) - 1, 160, dtype=np.float32)
        return np.clip(np.round(np.interp(x, xp, arr)), -32768, 32767).astype(np.int16)
    # Filtro leggero 3-tap prima della decimazione 3:2 per ridurre aliasing sopra 8 kHz.
    padded = np.empty(242, dtype=np.float32)
    padded[0] = arr[0]
    padded[1:241] = arr
    padded[241] = arr[-1]
    smooth = 0.25 * padded[:-2] + 0.5 * padded[1:-1] + 0.25 * padded[2:]
    idx = np.arange(240, dtype=np.float32)
    out = np.interp(_POS_24_TO_16, idx, smooth)
    return np.clip(np.round(out), -32768, 32767).astype(np.int16)


class WebRTCAEC:
    """Wrapper thread-safe su livekit.rtc.AudioProcessingModule (frame 10 ms @ 16 kHz)."""

    def __init__(self, enabled: bool | None = None):
        self._lock = threading.Lock()
        self._apm = None
        self._rtc = None
        self._last_dac_time: float | None = None
        self._err_logged = False
        self.enabled = False

        want = config.AEC_ENABLED if enabled is None else enabled
        if not want:
            return
        try:
            from livekit import rtc
            self._rtc = rtc
            self._apm = rtc.AudioProcessingModule(
                echo_cancellation=True,
                noise_suppression=True,
                high_pass_filter=True,
                auto_gain_control=False,
            )
            self.enabled = True
        except Exception as e:
            logger.info(f"[AEC] AudioProcessingModule non disponibile, pass-through: {e}")
            self.enabled = False

    def feed_reverse_24k(self, frame_240: np.ndarray, dac_time: float | None = None) -> None:
        if not self.enabled or self._apm is None:
            return
        self.feed_reverse_16k(resample_24k_to_16k(frame_240), dac_time=dac_time)

    def feed_reverse_16k(self, frame_160: np.ndarray, dac_time: float | None = None) -> None:
        if not self.enabled or self._apm is None or self._rtc is None:
            return
        pcm = np.asarray(frame_160, dtype=np.int16).reshape(-1)
        if len(pcm) != 160:
            return
        try:
            frame = self._rtc.AudioFrame(
                data=pcm.tobytes(),
                sample_rate=16000,
                num_channels=1,
                samples_per_channel=160,
            )
            with self._lock:
                if dac_time is not None:
                    self._last_dac_time = float(dac_time)
                self._apm.process_reverse_stream(frame)
        except Exception as e:
            if not self._err_logged:
                self._err_logged = True
                logger.warning(f"[AEC] errore elaborazione audio: {e}")

    def process_capture_16k(self, frame_160: np.ndarray, adc_time: float | None = None) -> np.ndarray:
        pcm = np.asarray(frame_160, dtype=np.int16).reshape(-1)
        if not self.enabled or self._apm is None or self._rtc is None or len(pcm) != 160:
            return pcm
        try:
            frame = self._rtc.AudioFrame(
                data=pcm.tobytes(),
                sample_rate=16000,
                num_channels=1,
                samples_per_channel=160,
            )
            with self._lock:
                if self._last_dac_time is not None and adc_time is not None:
                    delay_ms = int((self._last_dac_time - float(adc_time)) * 1000.0) + int(
                        config.AEC_DELAY_OFFSET_MS
                    )
                    delay_ms = max(0, min(500, delay_ms))
                    self._apm.set_stream_delay_ms(delay_ms)
                self._apm.process_stream(frame)
            return np.frombuffer(frame.data, dtype=np.int16).copy()
        except Exception as e:
            if not self._err_logged:
                self._err_logged = True
                logger.warning(f"[AEC] errore elaborazione audio: {e}")
            return pcm


aec = WebRTCAEC()
