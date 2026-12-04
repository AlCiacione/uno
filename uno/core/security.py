"""Sicurezza deterministica di UNO: blacklist, redactor, anti-esfiltrazione, 3-Tier shell e WYHIWR."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import time
import uuid

from .. import config
from . import state
from .events import Priority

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


# --- Anti-esfiltrazione outbound (Fase 3) -----------------------------------
_HIGH_ENTROPY_TOKEN = re.compile(r"\b[A-Za-z0-9_+/=]{32,}\b")


def _shannon_entropy(s: str) -> float:
    counts = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values()) if n else 0.0


def _has_high_entropy_token(text: str) -> bool:
    for m in _HIGH_ENTROPY_TOKEN.finditer(text):
        tok = m.group(0)
        has_digit = any(c.isdigit() for c in tok)
        has_alpha = any(c.isalpha() for c in tok)
        if has_digit and has_alpha and _shannon_entropy(tok) >= 4.0:
            return True
    return False


def check_outbound_allowed(
    text: str,
    local_snippets: Iterable[str] = (),
    extra_secrets: Iterable[str] = (),
    tainted: bool = False,
    outbound_count: int = 0,
) -> tuple[bool, str]:
    """Controllo deterministico anti-esfiltrazione per chiamate outbound in contesto tainted."""
    if not tainted:
        return True, ""
    text = str(text or "")
    if outbound_count >= config.TAINT_MAX_OUTBOUND:
        return False, f"limite chiamate di rete ({config.TAINT_MAX_OUTBOUND}) in contesto esterno raggiunto"
    if len(text) > config.TAINT_MAX_QUERY_CHARS:
        return False, f"query troppo lunga (>{config.TAINT_MAX_QUERY_CHARS} char) in contesto esterno"
    if redact_text(text, extra_secrets=extra_secrets) != text:
        return False, "rilevato segreto o percorso sensibile nel testo"
    if _has_high_entropy_token(text):
        return False, "rilevato token ad alta entropia nel testo"
    text_norm = " ".join(text.split()).lower()
    if len(text_norm) >= 24:
        for snippet in local_snippets:
            snip_norm = " ".join(str(snippet or "").split()).lower()
            if len(snip_norm) < 24:
                continue
            for i in range(len(text_norm) - 23):
                sub = text_norm[i:i + 24]
                if sum(c.isalnum() for c in sub) >= 12 and sub in snip_norm:
                    return False, "possibile esfiltrazione di contenuto da file locale letto nella sessione"
    return True, ""


# --- Classificatore Shell 3-Tier & Allowlist persistente --------------------
_TIER2_BINARIES = frozenset({
    "powershell", "pwsh", "cmd", "bash", "sh", "wsl",
    "mshta", "wscript", "cscript", "reg", "regedit",
    "bcdedit", "diskpart", "format", "net", "sc", "schtasks",
    "certutil", "bitsadmin", "curl", "wget", "iwr", "invoke-webrequest",
    "del", "erase", "rmdir", "rd", "rm",
})
_TIER2_FLAGS = frozenset({"-command", "-encodedcommand", "-enc", "-ec", "/c", "/k"})
_SHELL_META_RE = re.compile(r"(&&|\|\||[;|`<>]|\$\()")
_GIT_READONLY_SUBS = frozenset({"status", "log", "diff", "branch", "show", "rev-parse"})
_GIT_WRITE_FLAGS = frozenset({
    "-o", "--output", "-d", "--delete", "-m", "-f", "--force", "-c",
    "--exec", "--upload-pack", "--receive-pack", "--ext-diff",
})
_GIT_DESTRUCTIVE_SUBS = frozenset({"push", "reset", "clean", "rebase", "checkout"})
_WINGET_READONLY_SUBS = frozenset({"search", "list", "show"})
_WINGET_MUTATE_SUBS = frozenset({"install", "upgrade", "uninstall"})
_IPCONFIG_MUTATE_FLAGS = frozenset({"/release", "/renew", "/flushdns", "/registerdns", "/setclassid"})

_allow_lock = threading.Lock()


@dataclass(frozen=True)
class ShellDecision:
    tier: int
    allowed: bool
    needs_wyhiwr: bool
    reason: str
    allow_always_binary: str | None = None


def _norm_binary(exe: str) -> str:
    return os.path.splitext(os.path.basename(exe.strip()))[0].lower()


def load_shell_allow() -> set[str]:
    """Carica la allowlist persistita da [Consenti sempre] (solo binari non Tier-2)."""
    path = config.SHELL_ALLOW_FILE
    with _allow_lock:
        if not os.path.exists(path):
            return set()
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                return set()
            return {
                str(x).strip().lower()
                for x in data
                if isinstance(x, str) and x.strip() and str(x).strip().lower() not in _TIER2_BINARIES
            }
        except Exception:
            return set()


def add_shell_allow(binary: str) -> bool:
    """Salva atomicamente un binario in shell_allow.json (mai Tier-2)."""
    b = _norm_binary(binary)
    if not b or b in _TIER2_BINARIES:
        return False
    path = config.SHELL_ALLOW_FILE
    with _allow_lock:
        current = set()
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, list):
                    current = {str(x).strip().lower() for x in raw if isinstance(x, str) and x.strip()}
            except Exception:
                current = set()
        current.add(b)
        current -= _TIER2_BINARIES
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(sorted(current), f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True


def _arg_touches_blacklist(arg: str) -> bool:
    if is_path_blacklisted(arg):
        return True
    if "=" in arg:
        _, val = arg.split("=", 1)
        if val and is_path_blacklisted(val):
            return True
    return False


def classify_shell_command(argv: list[str], tainted: bool = False) -> ShellDecision:
    """Classifica un comando argv (shell=False) nei 3 Tier di sicurezza."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return ShellDecision(tier=2, allowed=False, needs_wyhiwr=False, reason="argv non valido")
    if not argv[0].strip():
        return ShellDecision(tier=2, allowed=False, needs_wyhiwr=False, reason="comando vuoto")
    for a in argv:
        if any(ch in a for ch in ("\x00", "\r", "\n")):
            return ShellDecision(tier=2, allowed=False, needs_wyhiwr=False, reason="caratteri di controllo non consentiti")
        if _SHELL_META_RE.search(a):
            return ShellDecision(tier=2, allowed=False, needs_wyhiwr=False, reason=f"metacarattere shell vietato in '{a}'")
        if _arg_touches_blacklist(a):
            return ShellDecision(tier=2, allowed=False, needs_wyhiwr=False, reason=f"percorso protetto in blacklist: {os.path.basename(a)}")

    bin_name = _norm_binary(argv[0])
    if bin_name in _TIER2_BINARIES:
        return ShellDecision(tier=2, allowed=False, needs_wyhiwr=False, reason=f"eseguibile vietato (Tier 2): {bin_name}")
    low_args = [a.lower() for a in argv[1:]]
    for a in low_args:
        if a in _TIER2_FLAGS or a.startswith(("-command=", "-encodedcommand=", "-enc=", "/c:", "/k:")):
            return ShellDecision(tier=2, allowed=False, needs_wyhiwr=False, reason=f"flag shell arbitrario vietato: {a}")

    # Tier 0: read-only strettamente validato (libero anche con tainted=True)
    if bin_name == "git" and low_args:
        sub = low_args[0]
        rest = low_args[1:]
        if sub in _GIT_READONLY_SUBS and not any(
            r in _GIT_WRITE_FLAGS or r.startswith(("--output=", "--git-dir=", "--work-tree="))
            or r == "-D" or r == "-M"
            for r in rest
        ) and not any(a in ("-D", "-M") for a in argv[2:]):
            return ShellDecision(tier=0, allowed=True, needs_wyhiwr=False, reason="git read-only (Tier 0)")
    elif bin_name == "winget" and low_args:
        sub = low_args[0]
        if sub in _WINGET_READONLY_SUBS and not any(r in ("-o", "--output") or r.startswith("--output=") for r in low_args[1:]):
            return ShellDecision(tier=0, allowed=True, needs_wyhiwr=False, reason="winget read-only (Tier 0)")
    elif bin_name == "ipconfig" and not any(r in _IPCONFIG_MUTATE_FLAGS for r in low_args):
        return ShellDecision(tier=0, allowed=True, needs_wyhiwr=False, reason="ipconfig read-only (Tier 0)")
    elif bin_name in ("ping", "where"):
        return ShellDecision(tier=0, allowed=True, needs_wyhiwr=False, reason=f"{bin_name} read-only (Tier 0)")
    elif bin_name == "uv" and (low_args == ["pip", "list"] or low_args in (["--version"], ["-v"])):
        return ShellDecision(tier=0, allowed=True, needs_wyhiwr=False, reason="uv read-only (Tier 0)")
    elif bin_name in ("python", "python3", "py") and low_args in (["--version"], ["-v"]):
        return ShellDecision(tier=0, allowed=True, needs_wyhiwr=False, reason="python version (Tier 0)")

    # Tier 1 distruttivi/esterni: sempre WYHIWR, mai [Consenti sempre]
    if bin_name == "git" and low_args and (
        low_args[0] in _GIT_DESTRUCTIVE_SUBS or any(r in ("-f", "--force", "--force-with-lease", "--hard") for r in low_args)
    ):
        return ShellDecision(tier=1, allowed=True, needs_wyhiwr=True, reason="operazione git esterna o distruttiva", allow_always_binary=None)
    if bin_name == "winget" and low_args and low_args[0] in _WINGET_MUTATE_SUBS:
        return ShellDecision(tier=1, allowed=True, needs_wyhiwr=True, reason=f"winget {low_args[0]}", allow_always_binary=None)

    # Tier 1 operativi in allowlist base o shell_allow.json (tainted fa da interruttore)
    base_spec = config.SHELL_BASE_ALLOW.get(bin_name, "__MISSING__")
    in_base = base_spec is None or (isinstance(base_spec, (set, frozenset, list, tuple)) and bool(low_args) and low_args[0] in base_spec)
    in_user_allow = bin_name in load_shell_allow()
    if in_base or in_user_allow:
        if tainted:
            return ShellDecision(tier=1, allowed=True, needs_wyhiwr=True, reason="contesto esterno non fidato", allow_always_binary=None)
        return ShellDecision(tier=1, allowed=True, needs_wyhiwr=False, reason="allowlist operativa (tainted=False)")

    # Qualsiasi altro eseguibile non Tier 2 -> WYHIWR (con [Consenti sempre] solo se pulito)
    return ShellDecision(
        tier=1,
        allowed=True,
        needs_wyhiwr=True,
        reason="comando non in allowlist",
        allow_always_binary=None if tainted else bin_name,
    )


# --- Registro Conferme WYHIWR (What You Hear Is What Runs) -----------------
_SI_WORDS = frozenset({"si", "sì", "confermo", "conferma", "ok", "okay", "vai", "procedi", "certo", "fallo", "esatto", "sicuro"})
_NO_WORDS = frozenset({"no", "non", "annulla", "aspetta", "fermo", "stop", "lascia", "lasciamo"})


def compute_action_hash(tool_name: str, args: dict) -> str:
    """SHA-256 canonico di (tool_name, args)."""
    canonical = json.dumps({"tool": tool_name, "args": args}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class PendingAction:
    action_id: str
    tool_name: str
    args: dict
    literal_summary: str
    sha256_hash: str
    expires_at: float
    tainted_warning: bool
    taint_sources: tuple[str, ...]
    allow_always_binary: str | None
    execute_fn: Callable[[], str]
    turno_creazione: int


_pending_lock = threading.Lock()
_pending_action: PendingAction | None = None


def clear_pending_actions() -> None:
    """Azzera l'eventuale azione WYHIWR in attesa (usato da shutdown, reset e test)."""
    global _pending_action
    with _pending_lock:
        _pending_action = None
    state.push_wyhiwr_ui(None)


def get_pending_action() -> PendingAction | None:
    """Ritorna l'azione pendente se presente e non scaduta; altrimenti None."""
    global _pending_action
    with _pending_lock:
        if _pending_action is None:
            return None
        if time.monotonic() > _pending_action.expires_at:
            _pending_action = None
            state.push_wyhiwr_ui(None)
            return None
        return _pending_action


def register_pending_action(
    tool_name: str,
    args: dict,
    literal_summary: str,
    execute_fn: Callable[[], str],
    *,
    tainted_warning: bool = False,
    taint_sources: Iterable[str] = (),
    allow_always_binary: str | None = None,
    ttl: float | None = None,
) -> PendingAction:
    """Registra una PendingAction legata ad hash SHA-256 e notifica l'EventBus."""
    global _pending_action
    ttl_s = float(ttl if ttl is not None else config.CONFERMA_WYHIWR_TTL)
    clean_args = dict(args or {})
    sources = tuple(str(s) for s in taint_sources if s)
    allow_bin = allow_always_binary if (allow_always_binary and not tainted_warning) else None
    action = PendingAction(
        action_id=uuid.uuid4().hex[:12],
        tool_name=tool_name,
        args=clean_args,
        literal_summary=literal_summary,
        sha256_hash=compute_action_hash(tool_name, clean_args),
        expires_at=time.monotonic() + ttl_s,
        tainted_warning=bool(tainted_warning),
        taint_sources=sources,
        allow_always_binary=allow_bin,
        execute_fn=execute_fn,
        turno_creazione=state.turno_utente,
    )
    with _pending_lock:
        _pending_action = action
    if state.event_bus is not None:
        state.event_bus.emit_threadsafe(
            Priority.USER_VOICE,
            "wyhiwr_request",
            {
                "action_id": action.action_id,
                "tool_name": action.tool_name,
                "literal_summary": action.literal_summary,
                "sha256_hash": action.sha256_hash,
                "ttl": ttl_s,
                "tainted_warning": action.tainted_warning,
                "taint_sources": list(action.taint_sources),
                "allow_always_binary": action.allow_always_binary,
            },
            source="security",
        )
    return action


def confirm_pending_action(
    expected_hash: str | None = None,
    *,
    action_id: str | None = None,
    source: str = "ui",
    allow_always: bool = False,
    user_text: str = "",
) -> tuple[bool, str]:
    """Verifica TTL, SHA-256 e fonte conferma; esegue solo se tutto e' integro."""
    global _pending_action
    with _pending_lock:
        action = _pending_action
        if action is None or time.monotonic() > action.expires_at:
            _pending_action = None
            state.push_wyhiwr_ui(None)
            return False, "Nessuna operazione in attesa di conferma."
        if action_id is not None and action.action_id != action_id:
            return False, "Azione non corrispondente."
        recomputed = compute_action_hash(action.tool_name, action.args)
        if recomputed != action.sha256_hash or (expected_hash is not None and expected_hash != recomputed):
            _pending_action = None
            state.push_wyhiwr_ui(None)
            return False, "Hash azione modificato o non valido: operazione annullata."
        if source == "voice":
            if state.turno_utente <= action.turno_creazione:
                return False, "Giacomo non ha ancora risposto: chiediglielo e aspetta la sua risposta."
            words = set(re.findall(r"\w+", str(user_text or "").lower()))
            _pending_action = None
            state.push_wyhiwr_ui(None)
            if words & _NO_WORDS or not (words & _SI_WORDS):
                return False, f"Giacomo non ha confermato: annullato ({action.literal_summary})."
        else:
            _pending_action = None
            state.push_wyhiwr_ui(None)

    if allow_always and action.allow_always_binary and not action.tainted_warning:
        add_shell_allow(action.allow_always_binary)

    return True, action.execute_fn()


def cancel_pending_action(action_id: str | None = None) -> str:
    """Annulla l'eventuale azione WYHIWR pendente e chiude il popup."""
    global _pending_action
    with _pending_lock:
        if _pending_action is None:
            state.push_wyhiwr_ui(None)
            return "Nessuna operazione in attesa."
        if action_id is not None and _pending_action.action_id != action_id:
            return "Azione non corrispondente."
        summary = _pending_action.literal_summary
        _pending_action = None
    state.push_wyhiwr_ui(None)
    return f"Operazione annullata: {summary}."
