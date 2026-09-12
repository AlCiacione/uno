"""Va importato per primo: registra le DLL CUDA di nvidia-* su Windows
PRIMA che faster-whisper/ctranslate2 vengano importati altrove."""
import os
import sys
import warnings

warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", category=FutureWarning)


def _setup_windows_cuda_dlls():
    if sys.platform != "win32":
        return
    try:
        import nvidia
        dirs = []
        for base in nvidia.__path__:
            if not os.path.isdir(base):
                continue
            for entry in os.listdir(base):
                for sub in ("bin", "lib"):
                    d = os.path.join(base, entry, sub)
                    if os.path.isdir(d):
                        os.add_dll_directory(d)
                        dirs.append(d)
        if dirs:
            os.environ["PATH"] = os.pathsep.join(dirs) + os.pathsep + os.environ.get("PATH", "")
    except ImportError:
        print(f"[BOOT] pacchetti nvidia-* non trovati in {sys.executable}", file=sys.stderr)


_setup_windows_cuda_dlls()
