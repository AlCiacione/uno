"""Orchestratore asyncio centrale di UNO 3.0 (thread uno-core)."""
import asyncio
import queue
import threading
import time

from .. import config
from ..audio import earcon, tts, vad
from ..daemon.context_watcher import ContextWatcher
from ..daemon.file_watcher import FileWatcher
from ..daemon.notifications import NotificationsWatcher
from ..llm import live
from ..logging_setup import logger
from ..tools import browser_cdp
from . import security, state
from .events import Event, EventBus, Priority
from .policy import PolicyEngine


def _log_latency():
    """Una riga per ciclo: tempi misurati dalla fine del parlato dell'utente."""
    t = state.timing

    def rel(key):
        return f"{t[key] - t['fine_parlato']:.2f}s" if key in t else "n/d"

    logger.info(
        f"LATENZA primo_audio_live={rel('primo_audio_live')} primo_audio={rel('primo_audio')} "
        f"attesa_sintesi_max={t.get('attesa_sintesi_max', 0.0):.2f}s"
    )


def run_interaction_cycle(bip: bool = True, prebuffer=None, attivo=None) -> bool:
    """earcon -> ascolto (VAD in streaming) -> Gemini 4 Live.

    'attivo': ricontrollato dopo aver preso il lock. Con F8 premuto piu' volte in fretta un
    ciclo in coda partiva dopo lo spegnimento e azzerava lo stop: microfono aperto a
    conversazione spenta. Lo stop si azzera PRIMA del controllo, cosi' uno spegnimento
    arrivato dopo resta valido."""
    with state.processing_lock:
        tts.wait_idle(timeout=0.5)
        state.stop_event.clear()
        if attivo is not None and not attivo():
            state.stop_event.set()
            return False
        tts.drain_pending()
        state.timing.clear()
        speech_enqueued = False
        try:
            state.phase = state.AgentPhase.LISTENING
            if bip and prebuffer is None:
                earcon.play("ascolto")
            state.set_status(config.UI_COLOR_LISTEN)
            live.prepara()  # pre-warm on-demand mentre l'utente parla

            chunk_q: queue.Queue = queue.Queue()
            spoke_flag = {"ok": False}

            def _produce_audio():
                try:
                    spoke_flag["ok"] = vad.stream_utterance_with_vad(
                        on_chunk=chunk_q.put,
                        prebuffer=prebuffer,
                    )
                    state.timing["fine_parlato"] = time.perf_counter()
                finally:
                    chunk_q.put(None)

            prod = threading.Thread(target=_produce_audio, daemon=True, name="uno-vad-stream")
            prod.start()
            try:
                eventi = live.avvia_stream(chunk_q)
                if state.stop_event.is_set():
                    prod.join(timeout=1.0)
                    return False
                now = time.perf_counter()
                state.timing.setdefault("fine_parlato", now)
                state.timing["primo_audio_live"] = now
                state.phase = state.AgentPhase.SPEAKING
                state.set_status(config.UI_COLOR_SPEAK)
                state.tts_queue.put(("live", tts.Flusso(live.solo_audio(eventi)), None))
                speech_enqueued = True
                prod.join(timeout=1.0)
                return True
            except live.LiveGiu as e:
                prod.join(timeout=1.0)
                if not live.disponibile():  # chiave rifiutata: dirlo una volta, niente tentativi a raffica
                    state.set_status(config.UI_COLOR_ERROR)
                    tts.say(live.motivo_non_disponibile())
                    speech_enqueued = True
                    return False
                if not spoke_flag["ok"] or state.stop_event.is_set():
                    return False
                logger.warning(f"[LIVE] turno stream fallito: {e}")
                state.set_status(config.UI_COLOR_ERROR)
                tts.say("Live non risponde, riprova tra un attimo.")
                speech_enqueued = True
                return True

        except Exception as e:
            state.set_status(config.UI_COLOR_ERROR)
            logger.error(f"Ciclo fallito: {e}")
        finally:
            if speech_enqueued:
                flush_done = threading.Event()
                try:
                    state.tts_queue.put((None, None, flush_done), timeout=2.0)
                    if not state.stop_event.is_set():
                        flush_done.wait(timeout=60.0)
                except Exception:
                    pass
            state.phase = state.AgentPhase.IDLE
            if state.stop_event.is_set():
                state.set_status(config.UI_COLOR_IDLE)
            if "primo_audio_live" in state.timing:
                _log_latency()
    return True


def _default_proactive_speak(text: str) -> None:
    """Annuncio proattivo via Edge TTS + PDA (0 token, mai apre Gemini Live)."""
    tts.wait_idle(timeout=0.5)
    state.stop_event.clear()
    state.phase = state.AgentPhase.SPEAKING
    state.set_status(config.UI_COLOR_SPEAK)
    try:
        earcon.play("promemoria")
        tts.say(text)
    finally:
        state.phase = state.AgentPhase.IDLE
        state.set_status(config.UI_COLOR_IDLE)


def run_system_turn(text: str, speak_fn=None) -> bool:
    """Consegna un esito di sistema (es. conferma UI) a Gemini Live senza chiudere la sessione."""
    with state.processing_lock:
        tts.wait_idle(timeout=0.5)
        state.stop_event.clear()
        tts.drain_pending()
        if not live.disponibile():
            (speak_fn or _default_proactive_speak)(text[:300])
            return True
        speech_enqueued = False
        try:
            state.phase = state.AgentPhase.THINKING
            state.set_status(config.UI_COLOR_THINK)
            eventi = live.avvia_sistema(text)
            state.phase = state.AgentPhase.SPEAKING
            state.set_status(config.UI_COLOR_SPEAK)
            state.tts_queue.put(("live", tts.Flusso(live.solo_audio(eventi)), None))
            speech_enqueued = True
            return True
        except live.LiveGiu as e:
            logger.warning(f"[LIVE] turno sistema fallito: {e}")
            (speak_fn or _default_proactive_speak)(text[:300])
            return True
        except Exception as e:
            state.set_status(config.UI_COLOR_ERROR)
            logger.error(f"Turno sistema fallito: {e}")
            return False
        finally:
            if speech_enqueued:
                flush_done = threading.Event()
                try:
                    state.tts_queue.put((None, None, flush_done), timeout=2.0)
                    if not state.stop_event.is_set():
                        flush_done.wait(timeout=60.0)
                except Exception:
                    pass
            state.phase = state.AgentPhase.IDLE
            state.set_status(config.UI_COLOR_IDLE)


class Orchestrator:
    """Consumer unico dell'EventBus su thread asyncio dedicato (uno-core)."""

    def __init__(
        self,
        bus: EventBus | None = None,
        policy: PolicyEngine | None = None,
        watchers: list | None = None,
        on_shutdown_hooks: list | None = None,
        speak_fn=None,
        maintenance_interval: float = 1.0,
    ):
        self.bus = bus or EventBus()
        self.policy = policy or PolicyEngine()
        self.on_shutdown_hooks = list(on_shutdown_hooks or [])
        self.speak_fn = speak_fn or _default_proactive_speak
        self.maintenance_interval = maintenance_interval

        self.watchers = list(watchers) if watchers is not None else [
            ContextWatcher(self.bus),
            NotificationsWatcher(self.bus),
            FileWatcher(self.bus),
        ]

        self._stop_async: asyncio.Event | None = None
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._conversazione = threading.Event()
        self._generazione = 0
        self._system_turns: queue.Queue[str] = queue.Queue(maxsize=8)

    def add_shutdown_hook(self, fn) -> None:
        self.on_shutdown_hooks.append(fn)

    def start(self, timeout: float = 5.0) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._thread_main, daemon=True, name="uno-core")
        self._thread.start()
        self._ready.wait(timeout=timeout)

    def stop(self) -> None:
        self.bus.emit_threadsafe(Priority.CRITICAL_STOP, "shutdown", source="stop")

    def join(self, timeout: float = 3.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _thread_main(self) -> None:
        asyncio.run(self._run())

    def _drain_system_turns(self) -> None:
        while True:
            try:
                sys_text = self._system_turns.get_nowait()
            except queue.Empty:
                return
            run_system_turn(sys_text, speak_fn=self.speak_fn)

    def _conversa_loop(self, gen: int, initial_prebuffer=None) -> None:
        zitto_da, bip, prebuf = time.monotonic(), True, initial_prebuffer

        def attivo():
            return self._conversazione.is_set() and gen == self._generazione

        while attivo():
            self._drain_system_turns()
            bip = run_interaction_cycle(bip, prebuffer=prebuf, attivo=attivo)
            prebuf = None
            if not live.disponibile() and gen == self._generazione:
                self._conversazione.clear()
                state.phase = state.AgentPhase.IDLE
                state.set_status(config.UI_COLOR_ERROR)
                return
            if bip:
                zitto_da = time.monotonic()
            elif (time.monotonic() - zitto_da) > config.CONVERSAZIONE_SILENZIO and gen == self._generazione:
                self._conversazione.clear()
                earcon.play("barge")
                state.phase = state.AgentPhase.IDLE
                state.set_status(config.UI_COLOR_IDLE)

    def _start_conversa(self, prebuffer=None) -> None:
        if not live.disponibile():
            state.stop_event.clear()
            tts.drain_pending()
            state.set_status(config.UI_COLOR_ERROR)
            tts.say(live.motivo_non_disponibile())
            return
        self._generazione += 1
        self._conversazione.set()
        threading.Thread(
            target=self._conversa_loop,
            args=(self._generazione, prebuffer),
            daemon=True,
            name="uno-conversa",
        ).start()

    def _handle_hotkey_toggle(self) -> None:
        if self._conversazione.is_set():
            self._conversazione.clear()
            state.stop_event.set()
            tts.drain_pending()
            earcon.play("barge")
            state.phase = state.AgentPhase.IDLE
            state.set_status(config.UI_COLOR_IDLE)
        else:
            self._start_conversa()

    def _handle_wakeword(self) -> None:
        if live.disponibile():
            live.prepara()  # pre-warm Live mentre l'utente pronuncia il comando
        if not self._conversazione.is_set():
            self._start_conversa()

    def _handle_barge_in(self, ev: Event) -> None:
        logger.info("[ORCH] barge-in rilevato: interrompo risposta")
        prebuf = (ev.payload or {}).get("prebuffer")
        self._conversazione.clear()
        state.stop_event.set()
        tts.drain_pending()
        self._start_conversa(prebuffer=prebuf)

    def _try_speak_proactive(self, text: str, priority: int) -> bool:
        if not state.processing_lock.acquire(blocking=False):
            return False
        try:
            self.speak_fn(text)
            self.policy.record_spoken(priority)
            return True
        except Exception as e:
            logger.warning(f"[ORCH] annuncio proattivo fallito: {e}")
            return False
        finally:
            state.processing_lock.release()

    def _speak_blocking(self, text: str) -> None:
        if not state.processing_lock.acquire(timeout=2.0):
            return
        try:
            self.speak_fn(text)
        except Exception as e:
            logger.warning(f"[ORCH] speak_fn fallito: {e}")
        finally:
            state.processing_lock.release()

    async def _handle_wyhiwr_request(self, ev: Event) -> None:
        payload = ev.payload or {}
        summary = str(payload.get("voice_summary") or payload.get("literal_summary") or "").strip()
        if not summary:
            return
        state.phase = state.AgentPhase.CONFIRMING
        state.push_wyhiwr_ui(payload)
        prefix = "Attenzione, dati esterni nel turno. " if payload.get("tainted_warning") else ""
        prompt_text = f"{prefix}Confermi di {summary}?"
        await asyncio.to_thread(self._speak_blocking, prompt_text)

    async def _handle_wyhiwr_decision(self, ev: Event) -> None:
        payload = ev.payload or {}
        decision = payload.get("decision")
        action_id = payload.get("action_id")
        if decision in ("confirm", "allow_always"):
            ok, msg = await asyncio.to_thread(
                security.confirm_pending_action,
                payload.get("sha256_hash"),
                action_id=action_id,
                source="ui",
                allow_always=(decision == "allow_always"),
            )
            state.phase = state.AgentPhase.IDLE
            state.set_status(config.UI_COLOR_IDLE)
            text = str(msg or "").strip()
            is_reset = (payload.get("tool_name") == "nuova_sessione") or text.startswith("Nuova sessione")
            if live.sessione_attiva() and not is_reset:
                state.mark_tainted("wyhiwr_result")
                framed = security.frame_untrusted("ESITO CONFERMA UI", text or ("Eseguito." if ok else "Fallito."), taint=False)
                try:
                    self._system_turns.put_nowait(framed)
                except queue.Full:
                    pass
                if not self._conversazione.is_set():
                    threading.Thread(target=self._drain_system_turns, daemon=True, name="uno-sys-turn").start()
            elif text and not is_reset:
                await asyncio.to_thread(self._speak_blocking, text[:300])
        elif decision == "cancel":
            cancel_msg = await asyncio.to_thread(security.cancel_pending_action, action_id)
            if live.sessione_attiva():
                live.accoda_contesto(f"[CONFERMA UI ANNULLATA] {cancel_msg}")
            state.phase = state.AgentPhase.IDLE
            state.set_status(config.UI_COLOR_IDLE)

    async def _handle_reset_session(self) -> None:
        while True:
            try:
                self._system_turns.get_nowait()
            except queue.Empty:
                break
        await asyncio.to_thread(security.clear_pending_actions)
        await asyncio.to_thread(live.azzera)  # niente handle di ripresa ne' history: sessione nuova davvero
        state.reset_taint()
        state.phase = state.AgentPhase.IDLE
        state.set_status(config.UI_COLOR_IDLE)
        await asyncio.to_thread(self._speak_blocking, "Sessione azzerata.")

    async def _handle_proactive(self, ev: Event) -> None:
        text = str((ev.payload or {}).get("text") or "").strip()
        if not text:
            return
        ok, _reason = self.policy.can_speak_now(ev.priority)
        if not ok:
            self.policy.defer(ev)
            return
        spoken = await asyncio.to_thread(self._try_speak_proactive, text, int(ev.priority))
        if not spoken:
            self.policy.defer(ev)

    async def _maintenance_loop(self) -> None:
        assert self._stop_async is not None
        while not self._stop_async.is_set():
            try:
                await asyncio.wait_for(self._stop_async.wait(), timeout=self.maintenance_interval)
                break
            except asyncio.TimeoutError:
                pass

            summary = self.policy.check_deferred_ready()
            if summary:
                await asyncio.to_thread(self._try_speak_proactive, summary, int(Priority.PROACTIVE_INFO))

            if config.LIVE_IDLE_CLOSE_SECONDS > 0:
                await asyncio.to_thread(live.chiudi_se_inattivo, config.LIVE_IDLE_CLOSE_SECONDS)

            if config.BROWSER_IDLE_CLOSE_SECONDS > 0:
                await asyncio.to_thread(browser_cdp.close_if_idle, config.BROWSER_IDLE_CLOSE_SECONDS)

    async def _execute_shutdown(self) -> None:
        logger.info("[ORCH] shutdown avviato")
        self._conversazione.clear()
        state.stop_event.set()
        security.clear_pending_actions()
        if self._stop_async is not None:
            self._stop_async.set()
        for hook in self.on_shutdown_hooks:
            try:
                await asyncio.to_thread(hook)
            except Exception as e:
                logger.debug(f"[ORCH] shutdown hook errore: {e}")

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        self.bus.attach_loop(loop)
        self._stop_async = asyncio.Event()
        state.event_bus = self.bus

        tasks = [
            asyncio.create_task(w.run(self._stop_async), name=type(w).__name__)
            for w in self.watchers
        ]
        tasks.append(asyncio.create_task(self._maintenance_loop(), name="maintenance"))
        self._ready.set()

        try:
            while not self._stop_async.is_set():
                ev = await self.bus.get()
                if ev.kind == "shutdown":
                    await self._execute_shutdown()
                    break
                if ev.kind == "hotkey_toggle":
                    self._handle_hotkey_toggle()
                elif ev.kind == "wakeword_triggered":
                    self._handle_wakeword()
                elif ev.kind == "barge_in":
                    self._handle_barge_in(ev)
                elif ev.kind in ("proactive_notice", "worker_result"):
                    await self._handle_proactive(ev)
                elif ev.kind == "wyhiwr_request":
                    await self._handle_wyhiwr_request(ev)
                elif ev.kind == "wyhiwr_decision":
                    await self._handle_wyhiwr_decision(ev)
                elif ev.kind == "reset_session":
                    await self._handle_reset_session()
        finally:
            self._stop_async.set()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if state.event_bus is self.bus:
                state.event_bus = None
            logger.info("[ORCH] loop uno-core terminato")
