# HANDOFF — UNO 3.0

## Overview & How It Works
UNO è un assistente vocale personale per Windows 11 (Python 3.12 + `uv`) basato su **due soli modelli**: **Gemini 4 Live** (`gemini-4-live`, voce bidirezionale on-demand con `LIVE_THINKING = "low"` e tool calling) + **DeepSeek V4.1 Flash (`deepseek-flash`, ~200 tk/s)** per delegazione automatica su problemi complessi (`pensaci_bene`), apprendimento memoria, vision schermo e futuri `reader.py`/Gatekeeper. Edge TTS + DSP PDA resta per gli annunci proattivi a 0 token e WYHIWR. Interfaccia a pallino Tkinter su main thread e tool locali sandboxati (la parte Android / `server.py` è stata rimossa per essere rifatta da zero in seguito).

Il piano di evoluzione **UNO 3.0** (`docs/uno_3_0/piano_tecnico_modulare.md`) prevede una riscrittura incrementale del solo core orchestratore (`main.py`, `core/state.py` + `events.py`, `policy.py`, `security.py`, `orchestrator.py`), mantenendo ed evolvendo per fasi i moduli foglia.

## Goal
Portare a termine l'evoluzione incrementale di UNO 3.0 su branch `uno-3.0`:
- **Fase 0** (completata, commit `4bb380c`): hardening sicurezza immediato e pulizia tool legacy.
- **Fase 1** (completata, commit `ade5edd`): core `asyncio` su thread dedicato (`uno-core`), `EventBus`, `Orchestrator`, Live on-demand, shutdown pulito, `context_watcher`, `notifications`, `file_watcher`, `Policy Engine` e annunci proattivi Edge+PDA.
- **Fase 2** (completata): WebRTC AEC 10 ms (`livekit`), callback ring-buffer TTS, Wake-word ONNX (`Hey Jarvis`), barge-in post-AEC con pre-buffer 300 ms e streaming audio reale su Live (`gemini-4-live`).
- **Fasi 3–4**: dispatcher unico + WYHIWR (`tainted` come interruttore + `[Consenti sempre]`) + shell 3-Tier + `reader.py` + worker asincrono (Fase 3); UI Automation COM e browser CDP isolato (Fase 4).

## Current Progress
- Branch attivo: `uno-3.0`.
- **Fase 0 completata e committata (`4bb380c`)**.
- **Fase 1 completata e verificata:**
  - `docs/uno_3_0/piano_tecnico_modulare.md`: aggiornati Step 3.2/3.3 con il modello `tainted` come interruttore + `[Consenti sempre]` (`uno/data/shell_allow.json`).
  - `uno/config.py`: aggiunte costanti Fase 1 (`LIVE_IDLE_CLOSE_SECONDS`, `CONTEXT_POLL_SECONDS`, `NOTIFICATIONS_POLL_SECONDS`, `NOTIFICATIONS_WHITELIST = []`, `WATCHED_DIRS = []`, `PROACTIVE_COOLDOWN_SECONDS`, `PROACTIVE_DEFER_TTL_SECONDS`, `DND_RELEASE_STABLE_SECONDS`, `GATEKEEPER_ENABLED = False`, `GATEKEEPER_MAX_PER_DAY = 12`, `GATEKEEPER_MIN_INTERVAL_SECONDS = 600`, `GATEKEEPER_FILE`).
  - `uno/core/events.py`: implementati `Priority` (`IntEnum`), `Event` (`@dataclass(order=True)`) e `EventBus` (`asyncio.PriorityQueue` + `publish_threadsafe` / `emit_threadsafe`).
  - `uno/core/state.py`: aggiunti `AgentPhase`, `PCState`, `TurnContext`, `pc_state`, `phase`, `event_bus` mantenendo retrocompatibilità totale.
  - `uno/daemon/`: creati `context_watcher.py` (Win32 `ctypes` + `psutil` + `winreg` microfono + privacy masking `"[privato]"` + anomalie RAM/disco >60s), `notifications.py` (whitelist rigida + fallback read-only copia temp `wpndatabase.db` + `-wal`/`-shm`), `file_watcher.py` (opzionale su `WATCHED_DIRS`).
  - `uno/core/policy.py`: implementati `PolicyEngine` (DND fullscreen/mic/muted/fase, cooldown 30 min su `PROACTIVE_INFO`, coda differita con dedup + TTL + finestra stabile 3s, Gatekeeper `NO_OP` con cap giornaliero persistito).
  - `uno/core/orchestrator.py` e `uno/main.py`: `Orchestrator` su thread `uno-core`, Live on-demand (rimosso `live.prepara()` dall'avvio; aggiunto `chiudi()` e `chiudi_se_inattivo()` in `uno/llm/live.py`), `stop_audio_stream()` in `uno/audio/vad.py`, `ferma()` e `AgentPhase` in `uno/server.py`, `promemoria` su `EventBus` in `uno/tools/tools.py`, shutdown pulito via `request_quit()` + watchdog 3s in `uno/ui/status_ui.py`.
  - `uno/core/test_orchestrator.py`: nuova suite offline completa.
  - **Pulizia Live-only + DeepSeek 4.1 Flash + rimozione Android committata (`ade5edd`)**.
  - **Upgrade `gemini-3.8-live` committato (`dbddb79`)**.
  - **Fase 2 completata e verificata:**
    - `pyproject.toml` / `uv.lock`: aggiunto `livekit==1.3.0`.
    - `uno/audio/aec.py` e `uno/audio/calibra_aec.py`: wrapper `livekit.rtc.AudioProcessingModule` su frame esatti da 10 ms (160 campioni @ 16 kHz), resampling `24->16 kHz` e utility di calibrazione `AEC_DELAY_OFFSET_MS`.
    - `uno/audio/tts.py`: `OutputStream` callback-driven a 10 ms (`blocksize=240`) con `_AudioRingBuffer`, feed continuo verso `aec.feed_reverse_24k`, `drain_pending()` svuota subito il ring buffer, aggiunto `stop_worker()`.
    - `uno/audio/wakeword.py`: `WakeWordDetector` su `onnxruntime` puro (catena 3 modelli openWakeWord, degradazione pulita se i file `.onnx` mancano, `--download` per scaricare `hey_jarvis_v0.1.onnx`).
    - `uno/audio/vad.py`: `InputStream` 10 ms (`blocksize=160` int16), `process_input_frame` (`AEC -> prebuffer 300ms -> barge-in post-AEC -> wakeword`), e `stream_utterance_with_vad`.
    - `uno/llm/live.py`, `uno/core/orchestrator.py`, `uno/main.py`: aggiunto `avvia_stream(chunk_queue)` per inviare l'audio a Live in tempo reale mentre l'utente parla, gestione `wakeword_triggered` (pre-warm Live) e `barge_in` (interruzione + riavvio col pre-buffer).
    - **Upgrade `gemini-4-live`:** `LIVE_MODEL = "gemini-4-live"` e `LIVE_THINKING = "low"` (`uno/config.py`, `uno/llm/live.py`, `tests/llm/test_live.py`). Benchmark WebSocket locale pronto in scratch (`bench_live.py`, non eseguibile dal sandbox per blocco proxy `HTTP 403` su WebSocket upgrade).
    - `uno/audio/test_aec_pipeline.py`: suite offline per AEC, ring-buffer, wake-word, barge-in, streaming VAD e Orchestrator.
  - **Audit & hardening post-Fase 2 completati e verificati:**
    - `uno/core/orchestrator.py` & `uno/main.py`: spostati `stop_event.clear()` e `tts.drain_pending()` dentro `processing_lock` (risolve race su barge-in); invertito ordine hook di shutdown (`tts.drain_pending` prima di `tts.stop_worker`).
    - `uno/tools/dispatcher.py`, `uno/tools/file_e_python.py`, `uno/core/security.py`, `uno/tools/python_runner.py`: applicato `turno_tainted` con conferma obbligatoria (`_chiedi`) su `open_url`, `open_app`, `python` e scritture/eliminazioni `file` anche in sandbox; blacklist percorsi condivisa da `security.blacklisted_dirs()` via `UNO_BLACKLIST_DIRS`/`UNO_BLACKLIST_EXTS`.
    - `uno/llm/pensa.py`: `_conta` protetto da `threading.Lock` e scrittura atomica (`.tmp` + `os.replace`).
    - `uno/llm/live.py`: unificati `_turno`/`_turno_stream` e `_eventi`/`_eventi_stream` (`_avvia_gen`).
    - Pulizia codice morto e dipendenze: rimossi `uno/text_processing.py`, `num2words` (`pyproject.toml`), `openrouter`, `tts.prewarm`/`blocchi_sintesi`, `state.TurnContext`, costanti inutilizzate in `config.py`, `_winrt_available()` in `notifications.py`, accoppiamento `tools.py -> tts.py`; aggiunto logging one-shot in `aec.py` e `wakeword.py` + caching nomi input ONNX in `wakeword.py`.
- Suite di test migrata a `pytest` in `tests/` (`conftest.py` con isolamento automatico di stato, log e `tmp_path`), rimossi i vecchi `uno/**/test_*.py` e aggiunti test offline per `uno/daemon/` (`context_watcher`, `file_watcher`, `notifications`), `uno/tools/dispatcher.py`, `uno/llm/live.py`, `uno/audio/tts.py` e `uno/audio/vad.py`:
  - Suite offline veloce: `uv run pytest -m "not network and not slow" -v` (101 passed, 1 skipped Windows symlink, 3 deselected in ~2.7s; coverage totale 58%).
  - Test lenti (`uv` + `matplotlib`): `uv run pytest -m slow -v`.
  - Test di rete (Edge TTS + SAPI): `uv run pytest -m network -v`.

## What Worked
- Disaccoppiare `EventBus` e `Orchestrator` su thread `uno-core` lasciando Tkinter sul main thread tramite `request_quit()` + `_tick()`.
- Testare `Orchestrator`, `PolicyEngine`, privacy masking e whitelist 100% offline con `speak_fn` e `PCState` mockati.

## What Didn't Work
- Nessun blocco nella Fase 1; resta da fare il test reale su Windows (avvio completo `uv run python -m uno.main` con fullscreen, timer e app Android).

## Next Steps
1. Test reale su Windows della Fase 2 (senza cuffie):
   - `uv run python -m uno.audio.wakeword --download`
   - `uv run python -m uno.audio.calibra_aec`
   - `uv run python -m uno.main`
2. Passare alla **Fase 3** di `docs/uno_3_0/piano_tecnico_modulare.md`:
   - Taint tracking completo e anti-esfiltrazione, mini-popup WYHIWR (`[Conferma]` / `[Consenti sempre]` / `[Annulla]`), terminale `shell.py` 3-Tier (`shell=False`), Dual-LLM `reader.py` (`tools=[]`) e `worker.py` asincrono.
