# HANDOFF — UNO 3.0

## Overview & How It Works
UNO è un assistente vocale personale per Windows 11 (Python 3.12 + `uv`) basato su **due soli modelli**: **Gemini 3.8 Live** (voce bidirezionale on-demand e tool calling) + **DeepSeek V4.1 Flash (`deepseek-flash`, ~200 tk/s)** per delegazione automatica su problemi complessi (`pensaci_bene`), apprendimento memoria, vision schermo e futuri `reader.py`/Gatekeeper. Edge TTS + DSP PDA resta per gli annunci proattivi a 0 token e WYHIWR. Interfaccia a pallino Tkinter su main thread e tool locali sandboxati (la parte Android / `server.py` è stata rimossa per essere rifatta da zero in seguito).

Il piano di evoluzione **UNO 3.0** (`docs/uno_3_0/piano_tecnico_modulare.md`) prevede una riscrittura incrementale del solo core orchestratore (`main.py`, `core/state.py` + `events.py`, `policy.py`, `security.py`, `orchestrator.py`), mantenendo ed evolvendo per fasi i moduli foglia.

## Goal
Portare a termine l'evoluzione incrementale di UNO 3.0 su branch `uno-3.0`:
- **Fase 0** (completata, commit `4bb380c`): hardening sicurezza immediato e pulizia tool legacy.
- **Fase 1** (completata): core `asyncio` su thread dedicato (`uno-core`), `EventBus`, `Orchestrator`, Live on-demand, shutdown pulito, `context_watcher`, `notifications`, `file_watcher`, `Policy Engine` (DND + cooldown + Gatekeeper `NO_OP` spento di default) e annunci proattivi Edge+PDA.
- **Fasi 2–4**: WebRTC AEC + wake-word ONNX + barge-in (Fase 2); dispatcher unico + WYHIWR (`tainted` come interruttore + `[Consenti sempre]`) + shell 3-Tier + `reader.py` + worker asincrono (Fase 3); UI Automation COM e browser CDP isolato (Fase 4).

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
  - **Upgrade `gemini-3.8-live` (`uno/llm/live.py` + `uno/tools/tools.py`):**
    - `session_resumption` (salvataggio `new_handle` da `session_resumption_update`, ripresa trasparente su riconnessione con fallback pulito se scaduto) + `history_config` (`initial_history_in_client_content=True`).
    - Tool calling asincrono `NON_BLOCKING` con `asyncio.create_task`, `scheduling=FunctionResponseScheduling.WHEN_IDLE` e gestione `tool_call_cancellation`.
    - Visione schermo diretta in Live (`invia_immagine` via `send_realtime_input(video=...)` in `pc(schermo)`, fallback DeepSeek solo se Live non attivo).
- Tutti i 7 test offline verdi (`ok`, exit code 0): `uno.test_core`, `uno.tools.test_tools`, `uno.tools.test_file_e_python`, `uno.llm.test_apprendimento`, `uno.llm.test_live`, `uno.core.test_security`, `uno.core.test_orchestrator`.

## What Worked
- Disaccoppiare `EventBus` e `Orchestrator` su thread `uno-core` lasciando Tkinter sul main thread tramite `request_quit()` + `_tick()`.
- Testare `Orchestrator`, `PolicyEngine`, privacy masking e whitelist 100% offline con `speak_fn` e `PCState` mockati.

## What Didn't Work
- Nessun blocco nella Fase 1; resta da fare il test reale su Windows (avvio completo `uv run python -m uno.main` con fullscreen, timer e app Android).

## Next Steps
1. Committare la Fase 1 su `uno-3.0` (e opzionalmente fare un quick smoke-test reale di `uno.main` su Windows).
2. Passare alla **Fase 2** di `docs/uno_3_0/piano_tecnico_modulare.md`:
   - Pipeline audio 10 ms + WebRTC AEC (`livekit.rtc.AudioProcessingModule` in `uno/audio/aec.py`, `tts.py` callback ring-buffer, `vad.py`, `calibra_aec.py`).
   - Wake-word locale ONNX (`Hey Jarvis` in `uno/audio/wakeword.py`) con pre-warm Live e barge-in post-AEC.
