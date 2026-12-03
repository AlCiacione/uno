"""Sicurezza deterministica di UNO: blacklist percorsi e redactor per i log."""
from collections.abc import Iterable
import functools
import os
from pathlib import Path
import re

BLACKLISTED_EXTENSIONS = {".pem", ".key", ".pfx", ".p12"}

_SECRET_PATTERNS = (
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bgsk_[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\btvly-[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bAIza[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer [REDACTED]"),
)

_SENSITIVE_PATH_PATTERNS = (
    re.compile(
        r"""(?i)[A-Za-z]:\\[^\s"'|;]*?(?:"""
        r"""\\\.ssh|\\\.gnupg|\\\.aws|\\\.azure"""
        r"""|\\Google\\Chrome\\User Data|\\Microsoft\\Edge\\User Data"""
        r"""|\\BraveSoftware|\\Microsoft\\Credentials|\\Microsoft\\Vault"""
        r"""|\\Microsoft\\Windows\\Notifications"""
        r"""|\\\.env(?:\.[^\s"'|;]*)?)(?:\\[^\s"'|;]*)?"""
    ),
    re.compile(r"""(?i)~[/\\]\.(?:ssh|gnupg|aws|azure)(?:[/\\][^\s"'|;]*)?"""),
    re.compile(r"""(?i)(?:^|(?<=[\s"'=:(]))[^\s"'|;]*[/\\]\.env(?:\.[^\s"'|;]*)?\b"""),
)


def _expand(path) -> str:
    return os.path.expanduser(os.fspath(path))


def _normalize_path(path) -> str:
    """Risolve symlink e normalizza il case per confronti sicuri su Windows."""
    expanded = _expand(path)
    resolved = str(Path(expanded).resolve(strict=False))
    return os.path.normcase(os.path.realpath(os.path.abspath(resolved)))


@functools.lru_cache(maxsize=None)
def blacklisted_dirs() -> tuple[str, ...]:
    """Directory sensibili risolte dinamicamente dall'ambiente corrente."""
    dirs = [
        os.path.join("~", ".ssh"),
        os.path.join("~", ".gnupg"),
        os.path.join("~", ".aws"),
        os.path.join("~", ".azure"),
    ]
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(appdata)
    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        for rel in (
            os.path.join("Google", "Chrome", "User Data"),
            os.path.join("Microsoft", "Edge", "User Data"),
            "BraveSoftware",
            os.path.join("Microsoft", "Credentials"),
            os.path.join("Microsoft", "Vault"),
            os.path.join("Microsoft", "Windows", "Notifications"),
        ):
            dirs.append(os.path.join(localappdata, rel))
    return tuple(_normalize_path(d) for d in dirs)


def _has_sensitive_component(norm_path: str) -> bool:
    """True se il path tocca .env/.env.*, chiavi private o id_rsa/id_ed25519."""
    parts = [part.lower() for part in Path(norm_path).parts if part]
    for part in parts:
        if part == ".env" or part.startswith(".env."):
            return True
    name = os.path.basename(norm_path).lower()
    if not name:
        return False
    if name.startswith(("id_rsa", "id_ed25519")):
        return True
    _, ext = os.path.splitext(name)
    return ext in BLACKLISTED_EXTENSIONS


def is_path_blacklisted(path) -> bool:
    """True se il percorso (o il target risolto di un symlink) e' in blacklist."""
    if path is None:
        return False
    raw = os.path.normcase(os.path.abspath(_expand(path)))
    if _has_sensitive_component(raw):
        return True
    norm = _normalize_path(path)
    if _has_sensitive_component(norm):
        return True
    for d in blacklisted_dirs():
        if norm == d or norm.startswith(d + os.sep):
            return True
    return False


def assert_path_allowed(path) -> str:
    """Solleva PermissionError se il percorso e' protetto; altrimenti ritorna il path reale."""
    if is_path_blacklisted(path):
        raise PermissionError(f"Accesso negato a percorso protetto: {os.path.basename(str(path))}")
    return os.path.realpath(_expand(path))


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Maschera chiavi API, token Bearer, segreti configurati e percorsi sensibili."""
    if not text:
        return text
    out = text
    for secret in extra_secrets:
        if isinstance(secret, str) and len(secret) >= 6:
            out = out.replace(secret, "[REDACTED]")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    for pattern in _SENSITIVE_PATH_PATTERNS:
        out = pattern.sub("[REDACTED_PATH]", out)
    return out
