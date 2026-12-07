"""Orchestratore asyncio centrale di UNO 3.0 (thread uno-core)."""
import asyncio
import queue
import re
import threading
import time

from .. import config
from ..audio import earcon, tts, vad
from ..daemon.context_watcher import ContextWatcher
from ..daemon.file_watcher import FileWatcher
from ..daemon.notifications import NotificationsWatcher
from ..llm import live
from ..logging_setup import logger, metrica
from ..tools import browser_cdp, tools
from . import security, state
from .events import Event, EventBus, Priority
from .policy import Consegna, PolicyEngine


def _risolvi_errori_live() -> None:
    """Rimuove gli errori/avvisi transitori di Live quando un turno va a buon fine."""
    for codice in ("live_rete", "live_server", "live_quota", "live_altro"):
        state.risolvi(codice)


def _e_frase_chiusura(testo: str) -> bool:
    """True se `testo` (senza punteggiatura/spazi extra) coincide con una frase di chiusura."""
    norm = " ".join(re.sub(r"[^\w\s]", "", (testo or "").lower()).split())
    return norm in config.CLOSE_CONVERSATION_PHRASES


def _fonte_da_evento(ev: Event) -> str:
    """Normalizza la fonte dell'annuncio per cooldown separati (chat/download/rete/generale)."""
    if ev.source == "notifications":
        return "chat"
    if ev.source == "file_watcher":
        return "download"
    if ev.source == "network":
        return "rete"
    return str((ev.payload or {}).get("fonte") or "generale")


def _registra_annuncio_in_live(testo: str, source: str = "") -> None:
    """Accoda in Live cio' che UNO ha appena detto con Edge (solo contesto pendente, 0 token)."""
    if not testo:
        return
    contenuto = (
        security.frame_untrusted("ANNUNCIO ESTERNO", testo, taint=False)
        if source in ("file_watcher", "notifications")
        else testo
    )
    live.accoda_contesto(f"[ANNUNCIO DI UNO, già detto a voce] {contenuto}")


def richiedi_arresto_emergenza(bus=None) -> None:
    """Blocca subito audio/TTS e accoda la pulizia completa dell'arresto d'emergenza (F67)."""
    state.stop_event.set()
    tts.drain_pending()
    target_bus = state.event_bus if bus is None else bus
    if target_bus is not None:
        target_bus.emit_threadsafe(Priority.CRITICAL_STOP, "emergency_stop", source="emergency")


def _log_latency():
    """Una riga per ciclo: tempi misurati dalla fine del parlato dell'utente."""
    t = state.timing

    def rel(key):
        return f"{t[key] - t['fine_parlato']:.2f}s" if key in t else "n/d"

    logger.info(
        f"LATENZA primo_audio_live={rel('primo_audio_live')} primo_audio={rel('primo_audio')} "
        f"attesa_sintesi_max={t.get('attesa_sintesi_max', 0.0):.2f}s"
    )


def run_interaction_cycle(
    bip: bool = True,
    prebuffer=None,
    attivo=None,
    interrompi=None,
    da_wakeword: bool = False,
) -> bool:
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
        esito_turno = "errore"
        try:
            state.phase = state.AgentPhase.LISTENING
            if bip and prebuffer is None and not da_wakeword:
                earcon.play("ascolto")
            live.prepara()  # pre-warm on-demand mentre l'utente parla

            chunk_q: queue.Queue = queue.Queue()
            spoke_flag = {"ok": False}

            def _produce_audio():
                try:
                    spoke_flag["ok"] = vad.stream_utterance_with_vad(
                        on_chunk=chunk_q.put,
                        prebuffer=prebuffer,
                        silence_duration=(
                            config.POST_BARGE_IN_SILENCE_DURATION
                            if prebuffer is not None
                            else config.VAD_SILENCE_DURATION
                        ),
                        interrompi=interrompi,
                        da_wakeword=da_wakeword,
                    )
                    state.timing["fine_parlato"] = time.perf_counter()
                    if spoke_flag["ok"] and not state.stop_event.is_set():
                        state.phase = state.AgentPhase.THINKING
                finally:
                    chunk_q.put(None)

            prod = threading.Thread(target=_produce_audio, daemon=True, name="uno-vad-stream")
            prod.start()
            try:
                eventi = live.avvia_stream(chunk_q)
                if state.stop_event.is_set():
                    esito_turno = "interrotto"
                    prod.join(timeout=1.0)
                    return False
                _risolvi_errori_live()
                now = time.perf_counter()
                state.timing.setdefault("fine_parlato", now)
                state.timing["primo_audio_live"] = now
                state.phase = state.AgentPhase.SPEAKING
                state.tts_queue.put(("live", tts.Flusso(live.solo_audio(eventi)), None))
                speech_enqueued = True
                esito_turno = "ok"
                prod.join(timeout=1.0)
                return True
            except live.LiveGiu as e:
                prod.join(timeout=1.0)
                tipo = getattr(e, "tipo", None) or live.classifica_errore(e)
                if not live.disponibile():
                    frase, testo_breve, livello, _ = live.ERRORI_LIVE.get(tipo, live.ERRORI_LIVE["altro"])
                    if tipo not in ("chiave", "quota"):
                        frase = live.motivo_non_disponibile() or frase
                    state.segnala(f"live_{tipo}", testo_breve, livello)
                    tts.say(frase)
                    speech_enqueued = True
                    return False
                if state.stop_event.is_set():
                    esito_turno = "interrotto"
                    return False
                if not spoke_flag["ok"]:
                    esito_turno = "silenzio"
                    return False
                frase, testo_breve, livello, retryable = live.ERRORI_LIVE.get(tipo, live.ERRORI_LIVE["altro"])
                logger.warning(f"[LIVE] turno stream fallito ({tipo}): {e}")
                state.segnala(f"live_{tipo}", testo_breve, livello)
                tts.say(frase)
                speech_enqueued = True
                return retryable

        except Exception as e:
            state.segnala("live_altro", "Errore nel turno", "errore")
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
            if "primo_audio_live" in state.timing:
                _log_latency()
                lat = max(0.0, state.timing["primo_audio_live"] - state.timing["fine_parlato"])
                metrica("turno", fine_parlato_a_primo_audio=round(lat, 3), esito=esito_turno)
            elif esito_turno in ("errore", "interrotto", "silenzio"):
                metrica("turno", esito=esito_turno)
    return True


def _default_proactive_speak(text: str) -> None:
    """Annuncio proattivo via Edge TTS + PDA (0 token, mai apre Gemini Live)."""
    tts.wait_idle(timeout=0.5)
    state.stop_event.clear()
    tts.drain_pending()
    prev_phase = state.phase
    state.phase = state.AgentPhase.SPEAKING
    fatto = threading.Event()
    try:
        earcon.play("promemoria")
        if not state.stop_event.is_set():
            tts.say(text, done=fatto, timeout=2.0)
            fatto.wait(timeout=10.0 + len(text) / 10.0)
    finally:
        state.phase = prev_phase if prev_phase == state.AgentPhase.CONFIRMING else state.AgentPhase.IDLE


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
            eventi = live.avvia_sistema(text)
            _risolvi_errori_live()
            state.phase = state.AgentPhase.SPEAKING
            state.tts_queue.put(("live", tts.Flusso(live.solo_audio(eventi)), None))
            speech_enqueued = True
            return True
        except live.LiveGiu as e:
            logger.warning(f"[LIVE] turno sistema fallito: {e}")
            (speak_fn or _default_proactive_speak)(text[:300])
            return True
        except Exception as e:
            state.segnala("live_altro", "Errore nel turno", "errore")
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
        state.policy_ref = self.policy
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
        self._letture: queue.Queue[tuple[str, str | None, str]] = queue.Queue(maxsize=4)
        self._task_attivi: set[asyncio.Task] = set()
        self._azione_lock: asyncio.Lock | None = None
        self._proactive_lock: asyncio.Lock | None = None
        self.last_heartbeat = time.monotonic()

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

    def _accoda_lettura(self, kind: str, action_id: str | None, testo: str) -> None:
        item = (kind, action_id, testo)
        try:
            self._letture.put_nowait(item)
        except queue.Full:
            try:
                self._letture.get_nowait()
            except queue.Empty:
                pass
            try:
                self._letture.put_nowait(item)
            except queue.Full:
                pass

    def _drain_letture(self, attivo) -> bool:
        parlato = False
        while attivo() and not state.stop_event.is_set():
            try:
                kind, action_id, testo = self._letture.get_nowait()
            except queue.Empty:
                break
            if kind == "wyhiwr":
                cur = security.get_pending_action()
                if cur is None or (action_id and cur.action_id != action_id):
                    continue
            self._speak_blocking(testo)
            if kind == "urgente":
                live.accoda_contesto(f"[AVVISO GIÀ DETTO] {testo}")
            parlato = True
        return parlato

    def _drain_system_turns(self) -> None:
        while True:
            try:
                sys_text = self._system_turns.get_nowait()
            except queue.Empty:
                return
            run_system_turn(sys_text, speak_fn=self.speak_fn)

    def _conversa_loop(self, gen: int, initial_prebuffer=None, da_wakeword: bool = False) -> None:
        zitto_da, bip, prebuf, dw = time.monotonic(), True, initial_prebuffer, da_wakeword

        def attivo():
            return self._conversazione.is_set() and gen == self._generazione

        try:
            while attivo():
                self._drain_system_turns()
                if self._drain_letture(attivo):
                    zitto_da = time.monotonic()
                    bip = True
                if not attivo():
                    break
                bip = run_interaction_cycle(
                    bip,
                    prebuffer=prebuf,
                    attivo=attivo,
                    interrompi=lambda: (not self._letture.empty()) or (not attivo()),
                    da_wakeword=dw,
                )
                prebuf = None
                dw = False
                if bip and _e_frase_chiusura(state.testo_utente) and gen == self._generazione:
                    self._conversazione.clear()
                    earcon.play("barge")
                    state.phase = state.AgentPhase.IDLE
                    break
                if not live.disponibile() and gen == self._generazione:
                    self._conversazione.clear()
                    state.phase = state.AgentPhase.IDLE
                    return
                if self._drain_letture(attivo):
                    zitto_da = time.monotonic()
                    bip = True
                elif bip:
                    zitto_da = time.monotonic()
                elif (time.monotonic() - zitto_da) > config.CONVERSAZIONE_SILENZIO and gen == self._generazione:
                    self._conversazione.clear()
                    earcon.play("barge")
                    state.phase = state.AgentPhase.IDLE
        finally:
            if not self._conversazione.is_set():
                while True:
                    try:
                        kind, _aid, testo = self._letture.get_nowait()
                    except queue.Empty:
                        break
                    if kind == "urgente":
                        self.policy.defer(
                            Event(Priority.PROACTIVE_URGENT, "proactive_notice", {"text": testo}, source="redefer")
                        )

    def _start_conversa(self, prebuffer=None, da_wakeword: bool = False) -> None:
        if not live.disponibile():
            state.stop_event.clear()
            tts.drain_pending()
            codice = "live_chiave" if (not config.GEMINI_API_KEY or live._chiave_errata) else "live_quota"
            state.segnala(codice, live.motivo_non_disponibile() or "Live non disponibile", "errore")
            tts.say(live.motivo_non_disponibile())
            return
        self._generazione += 1
        self._conversazione.set()
        threading.Thread(
            target=self._conversa_loop,
            args=(self._generazione, prebuffer, da_wakeword),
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
        else:
            if state.phase == state.AgentPhase.SPEAKING:
                state.stop_event.set()
                tts.drain_pending()
            if state.mic_assente:
                logger.warning("[ORCH] hotkey conversazione ignorata: microfono assente")
                tts.say("Non trovo il microfono.")
                return
            if state.mic_off:
                logger.info("[ORCH] hotkey conversazione riaccende il microfono spento")
                state.mic_off = False
            self._start_conversa()

    def _handle_mic_toggle(self) -> None:
        nuovo = not state.mic_off
        state.mic_off = nuovo
        logger.info(f"[ORCH] microfono {'spento' if nuovo else 'acceso'} (hotkey)")
        if nuovo and self._conversazione.is_set():
            self._conversazione.clear()
            state.stop_event.set()
            tts.drain_pending()
            earcon.play("barge")
            state.phase = state.AgentPhase.IDLE

    def _handle_wakeword(self, ev: Event | None = None) -> None:
        if live.disponibile():
            live.prepara()  # pre-warm Live mentre l'utente pronuncia il comando
        if not self._conversazione.is_set():
            dw = bool((ev.payload or {}).get("da_wakeword", True)) if ev else True
            self._start_conversa(da_wakeword=dw)

    def _handle_barge_in(self, ev: Event) -> None:
        logger.info("[ORCH] barge-in rilevato: interrompo risposta")
        prebuf = (ev.payload or {}).get("prebuffer")
        self._conversazione.clear()
        state.stop_event.set()
        tts.drain_pending()
        self._start_conversa(prebuffer=prebuf)

    def _try_speak_proactive(self, text: str, priority: int, *, fonte: str = "generale") -> bool:
        if not state.processing_lock.acquire(blocking=False):
            return False
        try:
            self.speak_fn(text)
            self.policy.record_spoken(priority, fonte=fonte)
            return True
        except Exception as e:
            logger.warning(f"[ORCH] annuncio proattivo fallito: {e}")
            return False
        finally:
            state.processing_lock.release()

    def _avvia_finestra_risposta(self) -> None:
        """Finestra di ascolto a 0 token dopo annunci urgenti o riepiloghi: apre Live solo se parli."""
        dur = config.PROACTIVE_REPLY_WINDOW_SECONDS
        if (
            dur <= 0
            or state.stop_event.is_set()
            or self._conversazione.is_set()
            or state.muted
            or state.mic_off
            or state.mic_assente
        ):
            return

        def _finestra():
            if not state.processing_lock.acquire(blocking=False):
                return
            prebuf = None
            try:
                if state.stop_event.is_set() or self._conversazione.is_set() or state.muted:
                    return
                state.phase = state.AgentPhase.LISTENING
                prebuf = vad.ascolta_inizio_voce(
                    dur,
                    interrompi=lambda: self._conversazione.is_set() or state.stop_event.is_set(),
                )
            finally:
                state.phase = state.AgentPhase.IDLE
                state.processing_lock.release()

            if (
                prebuf is not None
                and not self._conversazione.is_set()
                and not state.stop_event.is_set()
            ):
                self._start_conversa(prebuffer=prebuf)

        threading.Thread(target=_finestra, daemon=True, name="uno-reply-window").start()

    def _speak_blocking(self, text: str) -> None:
        if not state.processing_lock.acquire(timeout=2.0):
            return
        try:
            self.speak_fn(text)
        except Exception as e:
            logger.warning(f"[ORCH] speak_fn fallito: {e}")
        finally:
            state.processing_lock.release()

    def _lancia(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._task_attivi.add(t)

        def _done(task: asyncio.Task) -> None:
            self._task_attivi.discard(task)
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    logger.error(f"[ORCH] task asincrono fallito: {exc!r}")

        t.add_done_callback(_done)
        return t

    async def _handle_wyhiwr_request(self, ev: Event) -> None:
        payload = ev.payload or {}
        summary = str(payload.get("voice_summary") or payload.get("literal_summary") or "").strip()
        if not summary:
            return
        state.phase = state.AgentPhase.CONFIRMING
        state.push_wyhiwr_ui(payload)
        prefix = "Attenzione, dati esterni nel turno. " if payload.get("tainted_warning") else ""
        ui_only = bool(payload.get("ui_only"))
        action_id = payload.get("action_id")
        prompt_text = (
            f"{prefix}Conferma sul popup: {summary}"
            if ui_only
            else f"{prefix}Confermi di {summary}?"
        )
        if self._conversazione.is_set():
            self._accoda_lettura("wyhiwr", action_id, prompt_text)
        else:
            await asyncio.to_thread(self._speak_blocking, prompt_text)

    async def _handle_wyhiwr_decision(self, ev: Event) -> None:
        if self._azione_lock is not None:
            async with self._azione_lock:
                await self._do_wyhiwr_decision(ev)
        else:
            await self._do_wyhiwr_decision(ev)

    async def _do_wyhiwr_decision(self, ev: Event) -> None:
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

    async def _handle_reset_session(self) -> None:
        if self._azione_lock is not None:
            async with self._azione_lock:
                await self._do_reset_session()
        else:
            await self._do_reset_session()

    async def _do_reset_session(self) -> None:
        self._conversazione.clear()
        state.stop_event.set()
        tts.drain_pending()
        while True:
            try:
                self._system_turns.get_nowait()
            except queue.Empty:
                break
        await asyncio.to_thread(security.clear_pending_actions)
        await asyncio.to_thread(live.azzera)  # niente handle di ripresa ne' history: sessione nuova davvero
        state.reset_taint()
        state.phase = state.AgentPhase.IDLE
        await asyncio.to_thread(self._speak_blocking, "Sessione azzerata.")

    async def _handle_proactive(self, ev: Event) -> None:
        text = str((ev.payload or {}).get("text") or "").strip()
        if not text:
            return
        if self._proactive_lock is not None:
            async with self._proactive_lock:
                await self._do_proactive(ev, text)
        else:
            await self._do_proactive(ev, text)

    async def _do_proactive(self, ev: Event, text: str) -> None:
        fonte = _fonte_da_evento(ev)
        modo = self.policy.come_consegnare(
            ev.priority, conversazione=self._conversazione.is_set(), fonte=fonte
        )
        metrica("annuncio", fonte=ev.source or ev.kind, priorita=int(ev.priority), consegna=modo.value)
        if modo == Consegna.IN_CONVERSAZIONE:
            self._accoda_lettura("urgente", None, text)
            return
        if modo == Consegna.SUONO_E_CODA:
            earcon.play("promemoria")
            self.policy.defer(ev, suonato=True, fonte=fonte)
            return
        if modo == Consegna.CODA:
            self.policy.defer(ev, fonte=fonte)
            return
        spoken = await asyncio.to_thread(self._try_speak_proactive, text, int(ev.priority), fonte=fonte)
        if not spoken:
            self.policy.defer(ev, fonte=fonte)
            return
        _registra_annuncio_in_live(text, source=ev.source)
        if (
            int(ev.priority) == Priority.PROACTIVE_URGENT
            and not state.stop_event.is_set()
            and not self._conversazione.is_set()
            and not state.muted
        ):
            self._avvia_finestra_risposta()

    async def _handle_context_transition(self, kind: str) -> None:
        if self._proactive_lock is None:
            self._proactive_lock = asyncio.Lock()
        async with self._proactive_lock:
            res = self.policy.peek_deferred_ready(forza=True)
            if res is None:
                return
            items, summary, max_prio = res
            text = (
                f"Bentornato. {summary}"
                if kind in ("utente_tornato", "schermo_sbloccato") and not summary.startswith("Bentornato")
                else summary
            )
            spoken = await asyncio.to_thread(self._try_speak_proactive, text, max_prio)
            if spoken:
                self.policy.commit_deferred(items, record=True)
                if not state.stop_event.is_set() and not self._conversazione.is_set() and not state.muted:
                    self._avvia_finestra_risposta()

    async def _handle_emergency_stop(self) -> None:
        """Arresto d'emergenza F67: ferma conversazione, worker, conferme, browser e Live."""
        from ..agent.worker import worker

        logger.warning("ARRESTO D'EMERGENZA")
        self._conversazione.clear()
        self._generazione += 1
        state.stop_event.set()
        for q in (self._letture, self._system_turns):
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
        for t in list(self._task_attivi):
            t.cancel()
        if self._task_attivi:
            await asyncio.gather(*list(self._task_attivi), return_exceptions=True)
        await asyncio.to_thread(tts.drain_pending)
        await asyncio.to_thread(worker.shutdown)
        await asyncio.to_thread(security.clear_pending_actions)
        await asyncio.to_thread(browser_cdp.close_browser)
        await asyncio.to_thread(live.chiudi)
        earcon.play("barge")
        state.phase = state.AgentPhase.IDLE
        state.sottotitolo = ""
        state.tool_in_corso = False
        state.pulisci_condizioni()

    async def _maintenance_loop(self) -> None:
        assert self._stop_async is not None
        while not self._stop_async.is_set():
            try:
                await asyncio.wait_for(self._stop_async.wait(), timeout=self.maintenance_interval)
                break
            except asyncio.TimeoutError:
                pass
            self.last_heartbeat = time.monotonic()

            await asyncio.to_thread(vad.controlla_salute_audio)
            await asyncio.to_thread(tools.controlla_promemoria_scaduti)

            res = self.policy.peek_deferred_ready()
            if res is not None:
                items, summary, max_prio = res
                spoken = await asyncio.to_thread(self._try_speak_proactive, summary, max_prio)
                if spoken:
                    self.policy.commit_deferred(items, record=False)
                    _registra_annuncio_in_live(summary, source="riepilogo")
                    if not state.stop_event.is_set() and not self._conversazione.is_set() and not state.muted:
                        self._avvia_finestra_risposta()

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
        if self._task_attivi:
            for t in list(self._task_attivi):
                t.cancel()
            await asyncio.wait(list(self._task_attivi), timeout=2.0)
        for hook in self.on_shutdown_hooks:
            try:
                await asyncio.to_thread(hook)
            except Exception as e:
                logger.debug(f"[ORCH] shutdown hook errore: {e}")

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        self.bus.attach_loop(loop)
        self._stop_async = asyncio.Event()
        self._azione_lock = asyncio.Lock()
        self._proactive_lock = asyncio.Lock()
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
                if ev.kind == "emergency_stop":
                    await self._handle_emergency_stop()
                    continue
                if ev.kind == "hotkey_toggle":
                    self._handle_hotkey_toggle()
                elif ev.kind == "mic_toggle":
                    self._handle_mic_toggle()
                elif ev.kind == "wakeword_triggered":
                    self._handle_wakeword(ev)
                elif ev.kind == "barge_in":
                    self._handle_barge_in(ev)
                elif ev.kind in ("proactive_notice", "worker_result"):
                    self._lancia(self._handle_proactive(ev))
                elif ev.kind in ("utente_tornato", "fine_fullscreen", "fine_chiamata", "schermo_sbloccato"):
                    self._lancia(self._handle_context_transition(ev.kind))
                elif ev.kind == "wyhiwr_request":
                    self._lancia(self._handle_wyhiwr_request(ev))
                elif ev.kind == "wyhiwr_decision":
                    self._lancia(self._handle_wyhiwr_decision(ev))
                elif ev.kind == "reset_session":
                    self._lancia(self._handle_reset_session())
        finally:
            self._stop_async.set()
            all_tasks = list(tasks) + list(self._task_attivi)
            for t in all_tasks:
                t.cancel()
            if all_tasks:
                await asyncio.gather(*all_tasks, return_exceptions=True)
            if state.event_bus is self.bus:
                state.event_bus = None
            logger.info("[ORCH] loop uno-core terminato")
