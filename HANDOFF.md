# HANDOFF — UNO 3.0

## Overview & How It Works
UNO è un assistente vocale personale per Windows 11 (Python 3.12 + `uv`) basato su **due soli modelli**: **Gemini 4 Live** (`gemini-4-live`, voce bidirezionale on-demand con `LIVE_THINKING = "minimal"` e tool calling) + **DeepSeek V4.1 Flash (`deepseek-flash`, ~200 tk/s)** per delegazione automatica su problemi complessi (`pensaci_bene`), apprendimento memoria, vision schermo e `reader.py`. Edge TTS + DSP PDA resta per gli annunci proattivi a 0 token e WYHIWR. Interfaccia a pallino Tkinter su main thread e tool locali sandboxati (la parte Android / `server.py` è stata rimossa per essere rifatta da zero in seguito).

Il piano di evoluzione **UNO 3.0** (`docs/uno_3_0/piano_tecnico_modulare.md`) prevede una riscrittura incrementale del solo core orchestratore (`main.py`, `core/state.py` + `events.py`, `policy.py`, `security.py`, `orchestrator.py`), mantenendo ed evolvendo per fasi i moduli foglia.

**Pulizia anti over-engineering** (dopo `013876e`): rimossi Gatekeeper `NO_OP`, `register_tool` (punto di aggancio previsto per i client MCP), percorso voce non streaming, `llm/history.py` e downloader wake-word. Dove piano e cronologia qui sotto li citano, il codice non c'e' piu': si recupera con `git show 013876e:<percorso>`.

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
    - `uno/audio/wakeword.py`: `WakeWordDetector` su `onnxruntime` puro (catena 3 modelli openWakeWord, degradazione pulita se i file `.onnx` mancano; i modelli sono nel repo).
    - `uno/audio/vad.py`: `InputStream` 10 ms (`blocksize=160` int16), `process_input_frame` (`AEC -> prebuffer 300ms -> barge-in post-AEC -> wakeword`), e `stream_utterance_with_vad`.
    - `uno/llm/live.py`, `uno/core/orchestrator.py`, `uno/main.py`: aggiunto `avvia_stream(chunk_queue)` per inviare l'audio a Live in tempo reale mentre l'utente parla, gestione `wakeword_triggered` (pre-warm Live) e `barge_in` (interruzione + riavvio col pre-buffer).
    - **Upgrade `gemini-4-live`:** `LIVE_MODEL = "gemini-4-live"` e `LIVE_THINKING = "minimal"` (al 03/12/2026 con `low` o superiore il server non manda le tool call, provato anche su WebSocket puro; `live.py` manda le risposte dei tool in un unico blocco, senza `scheduling`, e col thinking chiude il turno solo su `interaction_status = IDLE`; su `gemini-4-live` non si manda `history_config`, che faceva andare in timeout l'input `testo=`) (`uno/config.py`, `uno/llm/live.py`, `tests/llm/test_live.py`). Benchmark WebSocket locale pronto in scratch (`bench_live.py`, non eseguibile dal sandbox per blocco proxy `HTTP 403` su WebSocket upgrade).
    - `uno/audio/test_aec_pipeline.py`: suite offline per AEC, ring-buffer, wake-word, barge-in, streaming VAD e Orchestrator.
  - **Audit & hardening post-Fase 2 completati e verificati:**
    - `uno/core/orchestrator.py` & `uno/main.py`: spostati `stop_event.clear()` e `tts.drain_pending()` dentro `processing_lock` (risolve race su barge-in); invertito ordine hook di shutdown (`tts.drain_pending` prima di `tts.stop_worker`).
    - `uno/tools/dispatcher.py`, `uno/tools/file_e_python.py`, `uno/core/security.py`, `uno/tools/python_runner.py`: applicato `turno_tainted` con conferma obbligatoria (`_chiedi`) su `open_url`, `open_app`, `python` e scritture/eliminazioni `file` anche in sandbox; blacklist percorsi condivisa da `security.blacklisted_dirs()` via `UNO_BLACKLIST_DIRS`/`UNO_BLACKLIST_EXTS`.
    - `uno/llm/pensa.py`: `_conta` protetto da `threading.Lock` e scrittura atomica (`.tmp` + `os.replace`).
    - `uno/llm/live.py`: unificati `_turno`/`_turno_stream` e `_eventi`/`_eventi_stream` (`_avvia_gen`).
    - Pulizia codice morto e dipendenze: rimossi `uno/text_processing.py`, `num2words` (`pyproject.toml`), `openrouter`, `tts.prewarm`/`blocchi_sintesi`, `state.TurnContext`, costanti inutilizzate in `config.py`, `_winrt_available()` in `notifications.py`, accoppiamento `tools.py -> tts.py`; aggiunto logging one-shot in `aec.py` e `wakeword.py` + caching nomi input ONNX in `wakeword.py`.
  - **Fix post-audit (`sistemare.md`, 03/12/2026):**
    - `uno/tools/file_e_python.py`: allowlist `_ENV_PERMESSE` per il subprocess `python`, conferma obbligatoria su `librerie` non vuote (senza doppia conferma da `dispatcher.py`), blocco eliminazione della root `SANDBOX` (`""`, `"."`, `"sandbox"`).
    - `uno/tools/dispatcher.py` & `uno/llm/live.py`: `memoria` aggiunta a `_TAINT_GATED`; `turno_tainted` persistente per tutta la sessione Live (azzerato solo a nuova sessione in `_apri`); `state.testo_utente` azzerato a ogni turno in `_eventi`.
    - `uno/core/orchestrator.py`: `state.stop_event.clear()` in `_default_proactive_speak` per non perdere annunci proattivi dopo l'hotkey.
    - `uno/tools/tools.py` & `uno/llm/apprendimento.py`: `memoria("dimentica", ...)` richiede almeno 4 caratteri salvo `esatto=True` usato da `apprendimento.applica`.
    - `uno/core/security.py`: `@functools.lru_cache` su `blacklisted_dirs()`.
    - `uno/daemon/notifications.py`: firma `_wpn_signature` (mtime+size DB/WAL) per saltare copie inutili e `continue` invece di `return` su errori transitori.
    - Pulizia codice morto e doc: rimossi metodi tool-history inutilizzati in `uno/llm/history.py`; aggiornati `uno/llm/pensa.py`, `uno/llm/live.py`, `uno/config.py` e `README.md`.
- Suite di test migrata a `pytest` in `tests/` (`conftest.py` con isolamento automatico di stato, log e `tmp_path`), rimossi i vecchi `uno/**/test_*.py` e aggiunti test offline per `uno/daemon/` (`context_watcher`, `file_watcher`, `notifications`), `uno/tools/dispatcher.py`, `uno/llm/live.py`, `uno/audio/tts.py` e `uno/audio/vad.py`:
  - Suite offline veloce: `uv run pytest -m "not network and not slow" -v` (111 passed, 1 skipped Windows symlink, 3 deselected in ~3.6s).
  - Test lenti (`uv` + `matplotlib`): `uv run pytest -m slow -v` (2 passed in ~38.5s).
  - Test di rete (Edge TTS + SAPI): `uv run pytest -m network -v`.

## What Worked
- Disaccoppiare `EventBus` e `Orchestrator` su thread `uno-core` lasciando Tkinter sul main thread tramite `request_quit()` + `_tick()`.
- Testare `Orchestrator`, `PolicyEngine`, privacy masking e whitelist 100% offline con `speak_fn` e `PCState` mockati.

## What Didn't Work
- Nessun blocco nella Fase 1; resta da fare il test reale su Windows (avvio completo `uv run python -m uno.main` con fullscreen, timer e app Android).

## Next Steps
1. Test reale su Windows della Fase 2 (senza cuffie):
   - `uv run python -m uno.audio.calibra_aec`
   - `uv run python -m uno.main`
2. Passare alla **Fase 3** di `docs/uno_3_0/piano_tecnico_modulare.md`:
   - Taint tracking completo e anti-esfiltrazione, mini-popup WYHIWR (`[Conferma]` / `[Consenti sempre]` / `[Annulla]`), terminale `shell.py` 3-Tier (`shell=False`), Dual-LLM `reader.py` (`tools=[]`) e `worker.py` asincrono.

## Toppe e debiti del percorso Live, da sistemare bene (03/12/2026)

### Introdotte oggi (upgrade a gemini-4-live)
1. **Risposte dei tool in blocco** (`_rispondi`): il tool veloce aspetta il lento. Obiettivo: ogni risultato appena pronto, senza dati inventati ne' risposta ripetuta (idee: `scheduling=SILENT` sui primi, solo in `minimal`; oppure attesa massima e poi si manda quello che c'e'). Uno a uno senza altro dava risposta doppia e dati inventati.
2. **`LIVE_THINKING = "minimal"`**: aggira le tool call che con `low`/superiori non arrivano (lato server). Riprovare piu' avanti.
3. **`_MAX_IN_PROGRESS` = 90 s**: controllato solo quando arriva un `turn_complete`; se il server tace scatta prima il timeout di 40 s.
4. **`_PAUSA_GRUPPO` = 0,3 s**: soglia scelta a mano.
5. **`history_config`** rimosso: se si torna a un modello Live precedente va ripristinato (con il controllo sul modello anche per `thinking_config`).
6. **`IDLE`** col thinking provato dal vivo solo senza tool; non sempre il server lo manda.

### Gia' presenti (trovate rileggendo il codice, non riprodotte)
7. **Timeout 40 s** (`_ATTESA_PRIMO_AUDIO`) piu' corto di `pensaci_bene` (DeepSeek ha 90 s, poi Hydrogen): un ragionamento lungo fa perdere il turno.
8. **Annullare un tool non lo ferma**: `to_thread` continua dopo barge-in/cancellazione, effetti collaterali compresi.
9. **Invio risposta tool fallito** (o sessione chiusa nel frattempo): il turno resta appeso fino al timeout.
10. **`chiudi_se_inattivo`** non guarda il lock del turno: un turno piu' lungo di 180 s verrebbe chiuso a meta'.
11. **Riconnessione** solo prima dell'invio: se la sessione cade a meta' di un turno in streaming l'utente deve ripetere.
12. **Sicurezza, taint**: `turno_tainted` si azzera a ogni turno ma il contenuto non fidato (web, schermo) resta nel contesto della sessione (Fase 3).
13. **Log `LATENZA` falsato in streaming**: `fine_parlato`/`primo_audio_live` vengono presi quando arriva il primo audio (`orchestrator.py`).
14. **Battute d'attesa** salvate per voce e frase, non per modello: restano quelle generate col modello precedente.
15. **Memoria** nel `system_instruction` fissata all'apertura: le novita' entrano solo con una sessione nuova.
16. **Tool `pc`/schermo** (frame inviato in sessione) mai provato su gemini-4-live.

### Testi superati
17. Docstring di `live.py`, `README.md` e il commento di `LiveGiu` parlano ancora del motore "classico" e di `MOTORE_VOCE`, che non esistono piu'.
18. `README.md` e docstring di `pensa.py` dicono Hydrogen poi DeepSeek; il codice fa il contrario.
