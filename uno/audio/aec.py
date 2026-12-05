"""Cancellazione dell'eco WebRTC (livekit.rtc.AudioProcessingModule) su frame da 10 ms."""
import threading
import time

import numpy as np

from .. import config
from ..core import state
from ..logging_setup import logger, metrica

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
        self._err_count = 0
        self._win_start = time.monotonic()
        self._win_frames = 0
        self._win_errors = 0
        self.enabled = False

        want = config.AEC_ENABLED if enabled is None else enabled
        if not want:
            return
        try:
            from livekit import rtc
            self._rtc = rtc
            self._apm = self._crea_apm(rtc)
            self.enabled = True
        except Exception as e:
            logger.info(f"[AEC] AudioProcessingModule non disponibile, pass-through: {e!r}")
            self.enabled = False

    @staticmethod
    def _crea_apm(rtc):
        return rtc.AudioProcessingModule(
            echo_cancellation=True,
            noise_suppression=True,
            high_pass_filter=True,
            auto_gain_control=False,
        )

    def reset(self) -> bool:
        """Ricrea AudioProcessingModule fuori dal lock e lo scambia atomicamente."""
        if self._rtc is None:
            return False
        try:
            nuovo = self._crea_apm(self._rtc)
        except Exception as e:
            logger.warning(f"[AEC] reset APM fallito: {type(e).__name__}: {e!r}")
            return False
        with self._lock:
            self._apm = nuovo
            self._last_dac_time = None
            self._err_count = 0
            self._win_start = time.monotonic()
            self._win_frames = 0
            self._win_errors = 0
            self.enabled = True
        return True

    def _eval_window_locked(self) -> bool:
        now = time.monotonic()
        if (now - self._win_start) < 10.0 and self._win_frames < 100:
            return False
        disabilitato = False
        if self._win_frames >= 20 and (self._win_errors / self._win_frames) > 0.10:
            self.enabled = False
            disabilitato = True
        self._win_start = now
        self._win_frames = 0
        self._win_errors = 0
        return disabilitato

    def _record_frame_locked(self) -> None:
        self._win_frames += 1

    def _record_error(self, op: str, exc: Exception, delay_ms: int | None = None) -> None:
        with self._lock:
            self._err_count += 1
            self._win_errors += 1
            count = self._err_count
            disabilitato = self._eval_window_locked()
        if count == 1 or count % 100 == 0:
            logger.warning(
                f"[AEC] errore elaborazione audio ({op}, n={count}, delay={delay_ms}): "
                f"{type(exc).__name__}: {exc!r}",
                exc_info=(count == 1),
            )
        metrica("aec_errore", op=op, err=f"{type(exc).__name__}: {exc!r}", count=count)
        if disabilitato:
            state.set_status(config.UI_COLOR_WARN)
            logger.warning("[AEC] troppi errori (>10% in 10s): AEC disattivato")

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
                if self._apm is None or not self.enabled:
                    return
                self._record_frame_locked()
                if dac_time is not None:
                    self._last_dac_time = float(dac_time)
                self._apm.process_reverse_stream(frame)
        except Exception as e:
            self._record_error("reverse", e)

    def process_capture_16k(self, frame_160: np.ndarray, adc_time: float | None = None) -> np.ndarray:
        pcm = np.asarray(frame_160, dtype=np.int16).reshape(-1)
        if not self.enabled or self._apm is None or self._rtc is None or len(pcm) != 160:
            return pcm
        delay_ms = None
        try:
            frame = self._rtc.AudioFrame(
                data=pcm.tobytes(),
                sample_rate=16000,
                num_channels=1,
                samples_per_channel=160,
            )
            with self._lock:
                if self._apm is None or not self.enabled:
                    return pcm
                self._record_frame_locked()
                if self._last_dac_time is not None and adc_time is not None:
                    delay_ms = int((self._last_dac_time - float(adc_time)) * 1000.0) + int(
                        config.AEC_DELAY_OFFSET_MS
                    )
                    delay_ms = max(0, min(500, delay_ms))
                    self._apm.set_stream_delay_ms(delay_ms)
                self._apm.process_stream(frame)
            return np.frombuffer(frame.data, dtype=np.int16).copy()
        except Exception as e:
            self._record_error("capture", e, delay_ms=delay_ms)
            return pcm


aec = WebRTCAEC()
