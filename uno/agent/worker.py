"""Worker asincrono in background per comandi shell e task lenti (> 2s)."""
from contextlib import contextmanager
from dataclasses import dataclass
import subprocess
import threading
from typing import Callable
import uuid

import psutil

from .. import config, costi
from ..core import security, state
from ..core.events import Priority
from ..logging_setup import tools_logger


def termina_albero(proc: subprocess.Popen | None) -> None:
    """Termina proc e tutti i processi figli ricorsivamente (evita processi orfani su timeout/cancel)."""
    if proc is None:
        return
    try:
        figli = psutil.Process(proc.pid).children(recursive=True)
    except Exception:
        figli = []
    for p in figli:
        try:
            p.kill()
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


@dataclass
class WorkerJob:
    task_id: str
    label: str
    status: str  # "running" | "done" | "error" | "timeout" | "cancelled"
    done_event: threading.Event
    output: str = ""
    proc: subprocess.Popen | None = None
    on_cancel: Callable[[], None] | None = None


class BackgroundWorker:
    """Gestisce esecuzioni lente in background con cap concorrenza, cap giornaliero e cleanup."""

    def __init__(self, max_concurrent: int | None = None):
        self.max_concurrent = max_concurrent if max_concurrent is not None else config.WORKER_MAX_CONCURRENT
        self._lock = threading.Lock()
        self._jobs: dict[str, WorkerJob] = {}
        self._tls = threading.local()
        self._call_jobs: dict[str, set[str]] = {}
        self._call_procs: dict[str, list[subprocess.Popen]] = {}
        self._cancelled_calls: set[str] = set()

    @contextmanager
    def bind_call(self, call_id: str):
        """Associa la chiamata LLM corrente (tool_call_id) ai job/processi avviati nel thread."""
        prev = getattr(self._tls, "call_id", None)
        self._tls.call_id = call_id
        try:
            yield
        finally:
            self._tls.call_id = prev
            with self._lock:
                self._call_jobs.pop(call_id, None)
                self._call_procs.pop(call_id, None)

    def register_proc(self, proc: subprocess.Popen) -> None:
        """Collega un Popen al WorkerJob o call_id corrente; se gia' annullato, termina l'albero subito."""
        job: WorkerJob | None = getattr(self._tls, "job", None)
        call_id: str | None = getattr(self._tls, "call_id", None)
        da_fermare = False
        with self._lock:
            if job is not None:
                job.proc = proc
                da_fermare = job.status == "cancelled"
            elif call_id:
                self._call_procs.setdefault(call_id, []).append(proc)
                da_fermare = call_id in self._cancelled_calls
        if da_fermare:
            termina_albero(proc)

    def unregister_proc(self, proc: subprocess.Popen) -> None:
        job: WorkerJob | None = getattr(self._tls, "job", None)
        call_id: str | None = getattr(self._tls, "call_id", None)
        with self._lock:
            if job is not None and job.proc is proc:
                job.proc = None
            if call_id and call_id in self._call_procs:
                self._call_procs[call_id] = [p for p in self._call_procs[call_id] if p is not proc]

    def cancel_call(self, call_id: str) -> bool:
        """Annulla tutti i job e i processi associati a un tool_call_id (es. tool_call_cancellation)."""
        cid = (call_id or "").strip()
        if not cid:
            return False
        with self._lock:
            if len(self._cancelled_calls) > 200:
                self._cancelled_calls.clear()
            self._cancelled_calls.add(cid)
            tids = list(self._call_jobs.pop(cid, ()))
            procs = list(self._call_procs.pop(cid, ()))
        annullati = False
        for tid in tids:
            res = self.cancel(tid)
            if res.startswith("Task ") and "annullato" in res:
                annullati = True
        for p in procs:
            termina_albero(p)
            annullati = True
        return annullati

    def _check_and_reserve(self) -> str | None:
        with self._lock:
            running = sum(1 for j in self._jobs.values() if j.status == "running")
            if running >= self.max_concurrent:
                return f"Troppi task in background attivi (max {self.max_concurrent}). Attendi o annullane uno."
            if not costi.conta("task"):
                return f"Limite giornaliero task in background raggiunto ({config.TETTI_GIORNO.get('task')})."
            return None

    def _emit_result(self, job: WorkerJob) -> None:
        bus = state.event_bus
        if bus is None:
            return
        if job.status == "cancelled":
            return
        # Va letto a voce: solo l'esito e, se fallisce, la prima riga utile; i dettagli con task('stato').
        nome = job.label.split()[0] if job.label else "in background"
        if job.status in ("error", "timeout"):
            prima = next((r.strip() for r in job.output.splitlines() if r.strip() and not r.startswith("[")), "")
            msg = f"Il task {nome} è fallito" + (f": {prima[:100]}" if prima else ".")
        else:
            msg = f"Il task {nome} è terminato. Chiedimi pure il risultato."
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
        except Exception as e:
            return f"Errore avvio comando: {security.redact_text(str(e))}"

        def _attendi():
            try:
                stdout, stderr = proc.communicate(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                termina_albero(proc)
                try:
                    proc.communicate(timeout=2)
                except Exception:
                    pass
                return "timeout", f"Comando interrotto dopo {int(timeout_s)} secondi."
            rc = proc.returncode
            raw = ((stdout or "") + (f"\n[STDERR]\n{stderr[-1000:]}" if rc and stderr else "")).strip()
            redacted = security.redact_text(raw)[:config.MAX_TOOL_OUTPUT_CHARS]
            return "done" if rc == 0 else "error", redacted or f"Terminato (codice {rc})."

        return self._avvia(label or " ".join(argv[:3]), _attendi, fast_wait, background, proc)

    def run_callable(self, label: str, fn, *, fast_wait: float | None = None, background: bool = False) -> str:
        """Esegue un callable lento nel worker (usato da python background)."""
        err = self._check_and_reserve()
        if err:
            return f"Bloccato: {err}"

        def _chiama():
            res = str(fn() or "Completato.")
            return "done", security.redact_text(res)[:config.MAX_TOOL_OUTPUT_CHARS]

        return self._avvia(label, _chiama, fast_wait, background)

    def _avvia(self, label, lavoro, fast_wait, background, proc=None) -> str:
        """Esegue lavoro() -> (status, output) in un thread; inline se finisce entro fast_wait."""
        wait_s = 0.0 if background else float(fast_wait if fast_wait is not None else config.WORKER_FAST_WAIT_SECONDS)
        job = WorkerJob(task_id=uuid.uuid4().hex[:8], label=label, status="running",
                        done_event=threading.Event(), proc=proc)
        call_id: str | None = getattr(self._tls, "call_id", None)
        already_cancelled = False
        with self._lock:
            self._jobs[job.task_id] = job
            if call_id:
                self._call_jobs.setdefault(call_id, set()).add(job.task_id)
                already_cancelled = call_id in self._cancelled_calls
            if len(self._jobs) > 50:
                done_ids = [k for k, v in self._jobs.items() if v.status != "running"]
                for k in done_ids[:-30]:
                    self._jobs.pop(k, None)
        if already_cancelled:
            self.cancel(job.task_id)
            return job.output
        bg_notified = threading.Event()

        def _monitor():
            self._tls.job = job
            try:
                status, output = lavoro()
            except Exception as e:
                status, output = "error", security.redact_text(str(e))
            finally:
                self._tls.job = None
            try:
                with self._lock:
                    if job.status != "cancelled":
                        job.status, job.output = status, output
            finally:
                job.done_event.set()
                tools_logger.info(f"[WORKER] {job.task_id} ({job.label}) -> {job.status}")
                if bg_notified.is_set():
                    self._emit_result(job)

        threading.Thread(target=_monitor, daemon=True, name=f"uno-worker-{job.task_id}").start()
        if wait_s > 0 and job.done_event.wait(timeout=wait_s):
            return job.output
        bg_notified.set()
        if job.done_event.is_set():
            return job.output
        return f"Operazione avviata in background (id={job.task_id}). Ti avviso appena finisce."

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
            on_cancel = j.on_cancel
        if proc is not None:
            termina_albero(proc)
        if on_cancel is not None:
            try:
                on_cancel()
            except Exception:
                pass
        j.done_event.set()
        return f"Task {tid} annullato."

    def reset_for_tests(self) -> None:
        self.shutdown()
        with self._lock:
            self._jobs.clear()
            self._call_jobs.clear()
            self._call_procs.clear()
            self._cancelled_calls.clear()

    def shutdown(self) -> None:
        with self._lock:
            running = [j for j in self._jobs.values() if j.status == "running"]
        for j in running:
            self.cancel(j.task_id)


worker = BackgroundWorker()
