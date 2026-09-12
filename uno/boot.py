"""Prepara le DLL CUDA opzionali prima di importare i moduli audio."""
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
        # Le wheel CUDA di PyTorch includono già le proprie DLL.
        return


_setup_windows_cuda_dlls()
