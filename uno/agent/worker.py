"""Worker asincrono in background per comandi shell e task lenti (> 2s)."""
from dataclasses import dataclass
from datetime import date
import subprocess
import threading
import time
import uuid

from .. import config
from ..core import security, state
from ..core.events import Priority
from ..logging_setup import tools_logger


@dataclass
class WorkerJob:
    task_id: str
    label: str
    status: str  # "running" | "done" | "error" | "timeout" | "cancelled"
    started_at: float
    done_event: threading.Event
    output: str = ""
    returncode: int | None = None
    proc: subprocess.Popen | None = None


class BackgroundWorker:
    """Gestisce esecuzioni lente in background con cap concorrenza, cap giornaliero e cleanup."""

    def __init__(
        self,
        max_concurrent: int | None = None,
        max_per_day: int | None = None,
    ):
        self.max_concurrent = max_concurrent if max_concurrent is not None else config.WORKER_MAX_CONCURRENT
        self.max_per_day = max_per_day if max_per_day is not None else config.WORKER_MAX_PER_DAY
        self._lock = threading.Lock()
        self._jobs: dict[str, WorkerJob] = {}
        self._day = date.today().isoformat()
        self._day_count = 0

    def _check_and_reserve(self) -> str | None:
        today = date.today().isoformat()
        with self._lock:
            if today != self._day:
                self._day = today
                self._day_count = 0
            running = sum(1 for j in self._jobs.values() if j.status == "running")
            if running >= self.max_concurrent:
                return f"Troppi task in background attivi (max {self.max_concurrent}). Attendi o annullane uno."
            if self._day_count >= self.max_per_day:
                return f"Limite giornaliero task in background raggiunto ({self.max_per_day})."
            self._day_count += 1
            return None

    def _emit_result(self, job: WorkerJob) -> None:
        bus = state.event_bus
        if bus is None:
            return
        if job.status == "cancelled":
            return
        msg = f"Task {job.label} ({job.task_id}) completato: {job.output[:240]}"
        if job.status in ("error", "timeout"):
            msg = f"Task {job.label} ({job.task_id}) fallito: {job.output[:240]}"
        bus.emit_threadsafe(
            Priority.WORKER_RESULT,
            "worker_result",
            {"task_id": job.task_id, "status": job.status, "text": msg, "key": f"worker:{job.task_id}"},
            source="worker",
        )

    def run_command(
        self,
        argv: list[str],
        *,
        cwd: str | None = None,
        env: dict | None = None,
        timeout: float | None = None,
        fast_wait: float | None = None,
        background: bool = False,
        label: str = "",
    ) -> str:
        """Lancia argv con shell=False; ritorna inline se finisce entro fast_wait, altrimenti va in background."""
        err = self._check_and_reserve()
        if err:
            return f"Bloccato: {err}"

        timeout_s = float(timeout if timeout is not None else config.SHELL_TIMEOUT)
        wait_s = 0.0 if background else float(fast_wait if fast_wait is not None else config.WORKER_FAST_WAIT_SECONDS)
        task_id = uuid.uuid4().hex[:8]
        lbl = label or " ".join(argv[:3])
        job = WorkerJob(
            task_id=task_id,
            label=lbl,
            status="running",
            started_at=time.monotonic(),
            done_event=threading.Event(),
        )
        try:
            proc = subprocess.Popen(
                argv,
                shell=False,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            job.proc = proc
        except Exception as e:
            return f"Errore avvio comando: {security.redact_text(str(e))}"

        with self._lock:
            self._jobs[task_id] = job
            if len(self._jobs) > 50:
                done_ids = [k for k, v in self._jobs.items() if v.status != "running"]
                for k in done_ids[:-30]:
                    self._jobs.pop(k, None)

        bg_notified = threading.Event()

        def _monitor():
            try:
                stdout, stderr = proc.communicate(timeout=timeout_s)
                rc = proc.returncode
                raw = ((stdout or "") + (f"\n[STDERR]\n{stderr[-1000:]}" if rc and stderr else "")).strip()
                redacted = security.redact_text(raw)[:config.MAX_TOOL_OUTPUT_CHARS]
                with self._lock:
                    if job.status != "cancelled":
                        job.returncode = rc
                        job.output = redacted or f"Terminato (codice {rc})."
                        job.status = "done" if rc == 0 else "error"
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.communicate(timeout=2)
                except Exception:
                    pass
                with self._lock:
                    if job.status != "cancelled":
                        job.status = "timeout"
                        job.output = f"Comando interrotto dopo {int(timeout_s)} secondi."
            except Exception as e:
                with self._lock:
                    if job.status != "cancelled":
                        job.status = "error"
                        job.output = security.redact_text(str(e))
            finally:
                job.done_event.set()
                tools_logger.info(f"[WORKER] {job.task_id} ({job.label}) -> {job.status}")
                if bg_notified.is_set():
                    self._emit_result(job)

        threading.Thread(target=_monitor, daemon=True, name=f"uno-worker-{task_id}").start()

        if wait_s > 0 and job.done_event.wait(timeout=wait_s):
            return job.output

        bg_notified.set()
        if job.done_event.is_set():
            return job.output
        return f"Operazione avviata in background (id={task_id}). Ti avviso appena finisce."

    def run_callable(self, label: str, fn, *, fast_wait: float | None = None, background: bool = False) -> str:
        """Esegue un callable lento nel worker (usato da python background)."""
        err = self._check_and_reserve()
        if err:
            return f"Bloccato: {err}"
        wait_s = 0.0 if background else float(fast_wait if fast_wait is not None else config.WORKER_FAST_WAIT_SECONDS)
        task_id = uuid.uuid4().hex[:8]
        job = WorkerJob(
            task_id=task_id,
            label=label,
            status="running",
            started_at=time.monotonic(),
            done_event=threading.Event(),
        )
        with self._lock:
            self._jobs[task_id] = job
        bg_notified = threading.Event()

        def _monitor():
            try:
                res = str(fn() or "Completato.")
                with self._lock:
                    if job.status != "cancelled":
                        job.output = security.redact_text(res)[:config.MAX_TOOL_OUTPUT_CHARS]
                        job.status = "done"
            except Exception as e:
                with self._lock:
                    if job.status != "cancelled":
                        job.status = "error"
                        job.output = security.redact_text(str(e))
            finally:
                job.done_event.set()
                if bg_notified.is_set():
                    self._emit_result(job)

        threading.Thread(target=_monitor, daemon=True, name=f"uno-worker-{task_id}").start()
        if wait_s > 0 and job.done_event.wait(timeout=wait_s):
            return job.output
        bg_notified.set()
        if job.done_event.is_set():
            return job.output
        return f"Operazione avviata in background (id={task_id}). Ti avviso appena finisce."

    def status(self, task_id: str = "") -> str:
        tid = (task_id or "").strip()
        with self._lock:
            if tid:
                j = self._jobs.get(tid)
                if not j:
                    return f"Task '{tid}' non trovato."
                return f"Task {j.task_id} ({j.label}): {j.status}" + (f" — {j.output[:200]}" if j.output else "")
            if not self._jobs:
                return "Nessun task in background registrato."
            lines = [f"{j.task_id} ({j.label}): {j.status}" for j in list(self._jobs.values())[-10:]]
            return "; ".join(lines)

    def cancel(self, task_id: str) -> str:
        tid = (task_id or "").strip()
        if not tid:
            return "Errore: specifica l'id del task da annullare."
        with self._lock:
            j = self._jobs.get(tid)
            if not j:
                return f"Task '{tid}' non trovato."
            if j.status != "running":
                return f"Task {tid} gia' terminato ({j.status})."
            j.status = "cancelled"
            j.output = "Annullato dall'utente."
            proc = j.proc
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        j.done_event.set()
        return f"Task {tid} annullato."

    def reset_for_tests(self) -> None:
        self.shutdown()
        with self._lock:
            self._jobs.clear()
            self._day = date.today().isoformat()
            self._day_count = 0

    def shutdown(self) -> None:
        with self._lock:
            running = [j for j in self._jobs.values() if j.status == "running"]
        for j in running:
            self.cancel(j.task_id)


worker = BackgroundWorker()
