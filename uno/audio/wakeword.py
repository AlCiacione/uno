"""Wake-word locale su onnxruntime puro (catena stile openWakeWord: mel -> embedding -> classifier)."""
from collections import deque
import os
import sys
import time
import urllib.request

import numpy as np
import onnxruntime as ort

from .. import config
from ..logging_setup import logger

_MEL_URL = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/melspectrogram.onnx"
_EMB_URL = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/embedding_model.onnx"
_JARVIS_URL = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/hey_jarvis_v0.1.onnx"


def download_default_models(models_dir: str | None = None) -> str:
    """Scarica i 3 modelli ONNX base (melspectrogram, embedding, hey_jarvis) in models_dir."""
    target_dir = models_dir or config.WAKEWORD_MODELS_DIR
    os.makedirs(target_dir, exist_ok=True)
    for name, url in (
        ("melspectrogram.onnx", _MEL_URL),
        ("embedding_model.onnx", _EMB_URL),
        ("hey_jarvis_v0.1.onnx", _JARVIS_URL),
    ):
        dst = os.path.join(target_dir, name)
        if not os.path.exists(dst):
            print(f"Scarico {name}...")
            urllib.request.urlretrieve(url, dst)
    return target_dir


class WakeWordDetector:
    """Rilevatore locale di wake-word su blocchi da 80 ms (1280 campioni @ 16 kHz)."""

    def __init__(
        self,
        model_path: str | None = None,
        threshold: float | None = None,
        cooldown_seconds: float | None = None,
        models_dir: str | None = None,
    ):
        self.model_path = model_path or config.WAKEWORD_MODEL_PATH
        self.models_dir = models_dir or os.path.dirname(self.model_path) or config.WAKEWORD_MODELS_DIR
        self.threshold = config.WAKEWORD_THRESHOLD if threshold is None else threshold
        self.cooldown_seconds = (
            config.WAKEWORD_COOLDOWN_SECONDS if cooldown_seconds is None else cooldown_seconds
        )

        self.available = False
        self._mel_sess = None
        self._emb_sess = None
        self._ww_sess = None
        self._mel_in = None
        self._emb_in = None
        self._ww_in = None
        self._err_logged = False
        self._audio_buf = np.zeros(0, dtype=np.int16)
        self._mel_buf = deque(maxlen=76)
        self._emb_buf = deque(maxlen=16)
        self._last_trigger = 0.0

        mel_path = os.path.join(self.models_dir, "melspectrogram.onnx")
        emb_path = os.path.join(self.models_dir, "embedding_model.onnx")
        if not (os.path.isfile(mel_path) and os.path.isfile(emb_path) and os.path.isfile(self.model_path)):
            logger.info(
                f"[WAKEWORD] modelli ONNX non trovati in {self.models_dir}: wake-word disattivato (F8 attivo)"
            )
            return

        try:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = opts.inter_op_num_threads = 1
            self._mel_sess = ort.InferenceSession(mel_path, opts, providers=["CPUExecutionProvider"])
            self._emb_sess = ort.InferenceSession(emb_path, opts, providers=["CPUExecutionProvider"])
            self._ww_sess = ort.InferenceSession(self.model_path, opts, providers=["CPUExecutionProvider"])
            self._mel_in = self._mel_sess.get_inputs()[0].name
            self._emb_in = self._emb_sess.get_inputs()[0].name
            self._ww_in = self._ww_sess.get_inputs()[0].name
            self.available = True
            logger.info(f"[WAKEWORD] modello caricato: {os.path.basename(self.model_path)}")
        except Exception as e:
            logger.warning(f"[WAKEWORD] caricamento ONNX fallito: {e}")
            self.available = False

    def reset(self) -> None:
        self._audio_buf = np.zeros(0, dtype=np.int16)
        self._mel_buf.clear()
        self._emb_buf.clear()

    def _score_block_80ms(self, block_1280: np.ndarray) -> float:
        x = block_1280.astype(np.float32).reshape(1, -1)
        mel = self._mel_sess.run(None, {self._mel_in: x})[0]
        # Normalizzazione standard openWakeWord: mel / 10 + 2
        mel = np.squeeze(mel) / 10.0 + 2.0
        if mel.ndim == 1:
            self._mel_buf.append(mel)
        else:
            for row in mel:
                self._mel_buf.append(row)

        if len(self._mel_buf) < 76:
            return 0.0

        mel_win = np.array(self._mel_buf, dtype=np.float32)[np.newaxis, :, :, np.newaxis]
        emb = self._emb_sess.run(None, {self._emb_in: mel_win})[0]
        self._emb_buf.append(np.squeeze(emb))
        if len(self._emb_buf) < 16:
            return 0.0

        emb_win = np.array(self._emb_buf, dtype=np.float32)[np.newaxis, :, :]
        prob = self._ww_sess.run(None, {self._ww_in: emb_win})[0]
        return float(np.ravel(prob)[0])

    def detect(self, frame_16k_int16: np.ndarray, now: float | None = None) -> bool:
        """Alimenta campioni 16 kHz int16; True se rileva wake-word fuori cooldown."""
        if not self.available:
            return False
        arr = np.asarray(frame_16k_int16, dtype=np.int16).reshape(-1)
        if len(arr) == 0:
            return False
        self._audio_buf = np.concatenate([self._audio_buf, arr])
        triggered = False
        now = time.monotonic() if now is None else now
        while len(self._audio_buf) >= 1280:
            blk = self._audio_buf[:1280]
            self._audio_buf = self._audio_buf[1280:]
            try:
                score = self._score_block_80ms(blk)
            except Exception as e:
                if not self._err_logged:
                    self._err_logged = True
                    logger.warning(f"[WAKEWORD] errore inferenza ONNX: {e}")
                continue
            if score >= self.threshold and (now - self._last_trigger) >= self.cooldown_seconds:
                self._last_trigger = now
                triggered = True
        return triggered


if __name__ == "__main__":
    if "--download" in sys.argv:
        d = download_default_models()
        print(f"Modelli scaricati in {d}")
    else:
        det = WakeWordDetector()
        print(f"available={det.available} model={det.model_path}")
