# Piano Tecnico Modulare — UNO 3.0

Piano di evoluzione incrementale di [AlCiacione/uno](../../README.md) basato sull'audit del codice reale e sulle scelte confermate. Ogni fase è **autoconsistente, testabile e rilasciabile indipendentemente**, così da poter lavorare a blocchi in sessioni separate senza mai lasciare UNO in uno stato rotto.

> [!IMPORTANT]
> **Strategia architetturale confermata:** **riscrittura del solo core orchestratore** ([main.py](../../uno/main.py), [state.py](../../uno/core/state.py) + nuovi `events.py`, `policy.py`, `security.py`, `orchestrator.py`), mantenendo intatti e refactorizzando incrementalmente i moduli foglia (`audio/`, `llm/`, `tools/`, `ui/status_ui.py`, `server.py`, `android/`).

---

## Architettura Target e Invarianti di Concorrenza

```mermaid
flowchart TD
    subgraph MainThread["Main Thread (Windows GUI)"]
        UI["StatusUI (Tkinter)\npallino + mini-popup WYHIWR"]
    end

    subgraph RealtimeThreads["Thread I/O Dedicati"]
        MIC["PortAudio Input 16kHz\n10ms -> AEC -> WakeWord / Silero VAD"]
        SPK["PortAudio Output 24kHz\nCallback RingBuffer + Reverse 24->16kHz"]
        HK["pynput GlobalHotKeys\nF8 / Ctrl+Alt+Spazio"]
        HTTP["server.py (0.0.0.0:8765)\nAndroid NDJSON (invariato)"]
        COM["COM Worker Thread\nUI Automation (Fase 4)"]
    end

    subgraph AsyncCore["Thread unico asyncio (uno-core)"]
        BUS["EventBus\nasyncio.PriorityQueue"]
        ORCH["Orchestrator\nStato + Pre-warm Live on-demand"]
        POL["Policy Engine\nDND + Cooldown + Coda differita + Gatekeeper NO_OP"]
        SEC["Security Engine\nTaint + WYHIWR SHA-256 + Blacklist + 3-Tier"]
        DAEMON["Daemon Watchers (0 token)\nContext + Notifications + FileWatcher"]
        WORK["Async Worker\nTask lunghi >2s in background"]
    end

    subgraph Brain["Cervello & Action Layer"]
        LIVE["Gemini Live (on-demand)"]
        CLASS["Motore Classico\nWhisper -> DeepSeek/Groq -> Edge+PDA"]
        EDGE["Annunci Proattivi & WYHIWR\nEdge TTS + PDA (0 token)"]
        READER["Dual-LLM Reader\ntools=[]"]
        TOOLS["Tools: file, python, shell,\nui_control, browser_cdp, ..."]
    end

    MIC --> BUS
    HK --> BUS
    HTTP --> BUS
    DAEMON --> BUS
    WORK --> BUS

    BUS --> ORCH
    ORCH <--> POL
    ORCH <--> SEC
    ORCH -->|queue.Queue| UI
    UI -->|eventi shutdown / click WYHIWR| BUS

    ORCH --> LIVE
    ORCH --> CLASS
    ORCH --> EDGE
    LIVE --> SPK
    CLASS --> SPK
    EDGE --> SPK

    LIVE --> TOOLS
    CLASS --> TOOLS
    TOOLS --> SEC
    TOOLS --> READER
    TOOLS --> WORK
    TOOLS --> COM
```

### Invarianti vincolanti in tutte le fasi
1. **Tkinter sul main thread:** [status_ui.py](../../uno/ui/status_ui.py) resta sul main thread (comunicazione solo via `queue.Queue` + `root.after`); nessun altro thread tocca widget Tk.
2. **Un solo event loop `asyncio` nel core:** gira su un thread dedicato (`uno-core`) e coordina Event Bus, Orchestratore, watcher, Worker asincrono e chiamate async.
3. **Zero costo a riposo:** `context_watcher`, `notifications`, `aec`, `wakeword` e `vad` girano al 100% in locale. Gemini Live **non** si apre all'avvio: si pre-scalda solo su wake-word/hotkey e si chiude dopo inattività.
4. **Retrocompatibilità Android:** [server.py](../../uno/server.py) mantiene gli stessi endpoint (`/ping`, `/chiedi`, `/leggi`) e formato NDJSON; nessuna modifica richiesta a `android/`. Le richieste esplicite da telefono **bypassano il DND locale** del PC.
5. **Test offline senza framework:** ogni nuovo modulo porta il proprio self-check eseguibile con `uv run python -m ...` basato su `assert`, nello stile di [test_core.py](../../uno/test_core.py).

---

## Panoramica delle Fasi (Esecuzione a Blocchi)

| Fase | Focus | Nuove dipendenze | Stato al termine della fase |
|---|---|---|---|
| **Fase 0** | Hardening sicurezza immediato su codice esistente | `psutil` | UNO 2.0 identico nell'uso ma blindato su percorsi, rete sandbox, memoria e log |
| **Fase 1** | Core `asyncio`, Event Bus, Context/Notifiche, Policy DND, Proattività Edge+PDA | *(nessuna extra)* | Daemon UNO 3.0 event-driven a costo 0 a riposo, proattività deterministica |
| **Fase 2** | WebRTC AEC 10ms, Wake-Word ONNX (`Hey Jarvis`), Pre-warm Live, Barge-In | `livekit` + `.onnx` | Attivazione e interruzione vocale senza cuffie, `F8` come fallback |
| **Fase 3** | Taint Tracking, WYHIWR (popup + TTS), Shell 3-Tier, Dual-LLM `reader.py`, Worker | *(nessuna extra)* | Terminale controllato, task in background, anti-injection/anti-esfiltrazione |
| **Fase 4** | Windows UI Automation (COM dedicato) + Browser CDP isolato on-demand | `comtypes`/`uiautomation`, `websockets` | Controllo app desktop e browser isolato solo su richiesta esplicita |

---

## Fase 0 — Hardening Sicurezza & Pulizia Preliminare

**Obiettivo:** chiudere subito le vulnerabilità emerse nell'audit senza ancora riscrivere il loop principale. Tempo ridotto, impatto immediato, zero regressioni.

### Step 0.1 — Blacklist percorsi hard-coded (`uno/core/security.py` v0)
* Creare `uno/core/security.py` con la prima parte del modulo: `is_path_blacklisted(path)` e `assert_path_allowed(path)`.
* Risoluzione obbligatoria con `Path(path).resolve(strict=False)` + `os.path.realpath` e confronto case-insensitive (`os.path.normcase`) su Windows.
* **Blacklist hard-coded** (bloccata anche in sola lettura, `elenca` e `cerca`):
  * `.env` e `.env.*` (incluso `.env` nella root del progetto)
  * `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.azure`
  * `%LOCALAPPDATA%\Google\Chrome\User Data`, `%LOCALAPPDATA%\Microsoft\Edge\User Data`, `%LOCALAPPDATA%\BraveSoftware`
  * `%APPDATA%`, `%LOCALAPPDATA%\Microsoft\Credentials`, `%LOCALAPPDATA%\Microsoft\Vault`, `%LOCALAPPDATA%\Microsoft\Windows\Notifications`
  * Estensioni chiavi private: `.pem`, `.key`, `.pfx`, `.p12`, `id_rsa*`, `id_ed25519*`.
* **Integrazione in [file_e_python.py](../../uno/tools/file_e_python.py):**
  * Chiamare `assert_path_allowed(p)` dentro [`_risolvi`](../../uno/tools/file_e_python.py#L81-L97) (copre automaticamente `leggi`, `scrivi`, `aggiungi`, `sposta`, `copia`, `elimina`, `elenca`, `cerca`).
  * Filtrare le voci in blacklist anche dentro [`_elenca`](../../uno/tools/file_e_python.py#L152-L156) e [`_cerca`](../../uno/tools/file_e_python.py#L162-L170) così non ne trapeli nemmeno l'esistenza.

### Step 0.2 — Blocco rete e blacklist in [python_runner.py](../../uno/tools/python_runner.py)
* Aggiungere la stessa blacklist hard-coded in [`_hook`](../../uno/tools/python_runner.py#L45-L66) **prima** del controllo `SANDBOX` / `CONSENTITI` / `LETTURA_LIBERA` (in modo che nemmeno un percorso confermato o `sys.path` possa leggere `.env` o credenziali).
* Bloccare la rete in uscita intercettando gli eventi audit `socket.connect`, `socket.bind`, `socket.getaddrinfo`, `urllib.Request` → `PermissionError("UNO_VIETATO|accesso alla rete non consentito|...")` (disabilitato di default tramite env `UNO_ALLOW_NET=0`).

### Step 0.3 — Protezione di [apprendimento.py](../../uno/llm/apprendimento.py) da Persistent Prompt Injection
* Aggiungere `turno_tainted = False` in [state.py](../../uno/core/state.py), resettato a inizio turno in [groq_client.py](../../uno/llm/groq_client.py) e [live.py](../../uno/llm/live.py) e impostato a `True` dentro [`_frame_untrusted`](../../uno/tools/tools.py#L28-L30).
* Aggiornare [`registra_turno`](../../uno/llm/apprendimento.py#L50-L61) per accettare `tainted=False`: se `tainted=True`, il turno **non** viene accodato per la revisione verso `memoria.json` (loggando una riga debug), impedendo che contenuti ostili diventino istruzioni permanenti nel `SYSTEM_PROMPT`.

### Step 0.4 — Pulizia tool legacy e Redactor log
* [`open_app`](../../uno/tools/tools.py#L213-L226): rimuovere `["cmd", "/c", "start", ...]`, usando `os.startfile(resolved)` (con fallback `subprocess.Popen([resolved], shell=False)`).
* [`_processo_attivo`](../../uno/tools/tools.py#L257-L261): sostituire `tasklist` con `psutil.process_iter(["name"])` (aggiungere `psutil` a [pyproject.toml](../../pyproject.toml)).
* [`_appunti`](../../uno/tools/tools.py#L328-L349): lettura clipboard via Win32 `ctypes` (`OpenClipboard` / `GetClipboardData(CF_UNICODETEXT)`) per sganciare `tools.py` da Tkinter.
* [logging_setup.py](../../uno/logging_setup.py): aggiungere un `logging.Filter` / formatter redactor su tutti gli handler che maschera chiavi API (valori da `.env` + regex `sk-*`, `gsk_*`, `tvly-*`, `AIza*`, `Bearer ...`) e percorsi in blacklist.

### Criteri di verifica — Fase 0
* Tutti i test esistenti verdi: `test_core`, `test_tools`, `test_file_e_python`, `test_groq_client`, `test_apprendimento`, `test_live`.
* Nuovo `uno/core/test_security.py` (offline `assert`):
  * Path traversal (`../.env`, symlink verso `~/.ssh`, `%LOCALAPPDATA%\Google\Chrome\User Data`) rifiutati in `file()` e in `python_runner.py`.
  * Script sandbox che chiama `socket.create_connection` o `urllib.request.urlopen` bloccato con `UNO_VIETATO`.
  * Turno con `tainted=True` ignorato da `apprendimento.registra_turno`.
  * Redactor log oscura chiavi API e token Bearer.

---

## Fase 1 — Sistema Nervoso: Orchestratore `asyncio`, Event Bus, Context Watcher e Proattività Base

**Obiettivo:** sostituire il vecchio loop sincrono di [main.py](../../uno/main.py) con l'architettura event-driven su `asyncio` (costo 0 a riposo, proattività deterministica via Edge+PDA, Gatekeeper `NO_OP` spento dietro flag).

### Step 1.1 — Event Bus e Stato Strutturato (`uno/core/events.py`, `uno/core/state.py`)
* **`uno/core/events.py`:**
  * `Priority` (`IntEnum`): `CRITICAL_STOP=0`, `USER_VOICE=10`, `USER_REMOTE=15`, `WORKER_RESULT=20`, `PROACTIVE_URGENT=30`, `PROACTIVE_INFO=40`, `GATEKEEPER_TICK=50`, `SYSTEM=60`.
  * `Event` dataclass ordinabile (`priority`, `seq`, `kind`, `payload`, `ts`, `source`).
  * `EventBus`: wrapper su `asyncio.PriorityQueue` con `publish(event)` (async) e `publish_threadsafe(event)` (per callback `pynput`, `server.py`, `StatusUI`, timer).
* **`uno/core/state.py`:**
  * Mantenere la compatibilità con i campi usati dai moduli foglia (`stop_event`, `audio_queue`, `tts_queue`, `muted`, `mic_level`, `tts_level`, `timing`, `set_status`, `poll_status`).
  * Aggiungere `PCState` dataclass (in RAM, 0 token): `active_window_title`, `active_process`, `is_fullscreen`, `mic_in_use_by_others`, `cpu_pct`, `ram_pct`, `idle_seconds`, `updated_at`.
  * Aggiungere `TurnContext` dataclass: `turn_id`, `source`, `user_text`, `tainted`, `taint_sources`, `started_at`.
  * Aggiungere `AgentPhase` (`IDLE`, `LISTENING`, `THINKING`, `SPEAKING`, `CONFIRMING`).

### Step 1.2 — Orchestratore `asyncio`, Live On-Demand e Shutdown Pulito (`uno/core/orchestrator.py`, riscrittura [main.py](../../uno/main.py))
* **`uno/core/orchestrator.py`:**
  * Unico consumer dell'`EventBus` sul thread `uno-core` (`asyncio.run`).
  * Gestisce la macchina a stati (conversazione fluida accesa/spenta da `HOTKEY_TOGGLE`, ascolto VAD, routing Live/Classico, interruzione immediata su `CRITICAL_STOP`).
  * **Live on-demand:** rimuovere `live.prepara()` dall'avvio in [main.py](../../uno/main.py#L161). La sessione Live viene aperta solo quando inizia un turno vocale (o al wake-word in Fase 2) e chiusa automaticamente dopo `LIVE_IDLE_CLOSE_SECONDS` (default `180`s) di inattività.
  * **Bridge `server.py`:** esporre `orchestrator.submit_remote_turn(...)` via `asyncio.run_coroutine_threadsafe`. Bypassa il DND locale; ritorna `409` se un turno vocale è in corso (stesso comportamento attuale verso Android).
  * **Migrazione `promemoria` ([tools.py](../../uno/tools/tools.py#L276-L304)):** timer e fine processo pubblicano `Event(PROACTIVE_URGENT, "proactive_notice", ...)` sul bus invece di chiamare direttamente `tts.say()`.
  * **Annunci proattivi via Edge TTS + PDA:** un handler dedicato pronuncia i messaggi proattivi tramite `earcon.play("promemoria")` + `tts.say(text)` senza mai aprire Gemini Live (costo 0).
* **Shutdown pulito ([status_ui.py](../../uno/ui/status_ui.py) + [main.py](../../uno/main.py)):**
  * Sostituire `os._exit(0)` in [`StatusUI._quit`](../../uno/ui/status_ui.py#L49-L52) con evento `SHUTDOWN` sul bus: ferma watcher, listener `pynput`, server HTTP, chiude sessione Live e stream audio, poi `root.quit()` (con watchdog di emergenza a 3s).

### Step 1.3 — Daemon Watchers Locali (`uno/daemon/`)
* **`uno/daemon/context_watcher.py`** (polling ogni `1.5`s, costo 0):
  * Finestra attiva via `ctypes` Win32 (`GetForegroundWindow`, `GetWindowTextW`, `GetWindowThreadProcessId`) + nome processo via `psutil`.
  * **Privacy filter immediato:** titoli di processi fuori whitelist osservata o di app sensibili (password manager come KeePass/Bitwarden/1Password, finestre `InPrivate`/`Incognito`) vengono sostituiti in RAM con `"[privato]"` prima di aggiornare `PCState` e non vengono mai loggati.
  * Fullscreen detection (`GetWindowRect` vs `GetMonitorInfoW`, escludendo shell/desktop `explorer.exe`).
  * Microfono occupato da altri processi: lettura `winreg` su `HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone` (`LastUsedTimeStop == 0`, escludendo il processo corrente di UNO).
  * Idle utente (`GetLastInputInfo`) e rilevazione anomalie sostenute (es. RAM > `92%` o disco < `5 GB` per > 60s → evento `PROACTIVE_INFO` una tantum con cooldown).
* **`uno/daemon/notifications.py`:**
  * Probe all'avvio di WinRT `UserNotificationListener`.
  * Se negato/non disponibile senza packaging MSIX: fallback automatico su lettura in sola lettura di una copia temporanea di `%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db` (accesso confinato internamente al daemon, polling ogni `3`s tracciando l'ultimo timestamp visto).
  * Se entrambi falliscono: degradazione silenziosa (log `INFO`, daemon continua normalmente).
  * **Whitelist rigida** configurabile in [config.py](../../uno/config.py): `NOTIFICATIONS_WHITELIST = []` di default (con esempi commentati pronti: WhatsApp, Telegram, Outlook/Thunderbird, Discord). Tutto ciò che non è in whitelist viene scartato immediatamente senza log.
* **`uno/daemon/file_watcher.py`** (opzionale):
  * Attivo solo se `WATCHED_DIRS` in [config.py](../../uno/config.py) non è vuoto (default `[]`, con esempio commentato per `Download`).
  * Rileva file completati (ignora `.crdownload`, `.part`, `.tmp` e attende dimensione stabile per 2s) → pubblica `PROACTIVE_INFO`.

### Step 1.4 — Policy Engine e Gatekeeper `NO_OP` (`uno/core/policy.py`)
* **DND Engine:** blocca gli interventi proattivi se `is_fullscreen`, `mic_in_use_by_others`, `state.muted` o stato conversazione `!= IDLE`.
* **Deferred Queue:** accoda gli eventi proattivi bloccati (con dedup per chiave e TTL es. 2 ore) e li rilascia con un breve riepilogo vocale (Edge+PDA) quando DND torna libero da almeno `3`s.
* **Cooldown globale:** `PROACTIVE_COOLDOWN_SECONDS = 1800` (30 min) per eventi informativi/gatekeeper; i timer espliciti chiesti dall'utente (`PROACTIVE_URGENT`) non subiscono il cooldown da 30 min (rispettano comunque conversazione attiva e DND).
* **Gatekeeper `NO_OP`:**
  * Predisposto in `policy.py`, **spento di default** (`GATEKEEPER_ENABLED = False` in [config.py](../../uno/config.py)).
  * Cap giornaliero persistito in `uno/data/gatekeeper.json` (`GATEKEEPER_MAX_PER_DAY = 12`, rate limit minimo 10 min tra valutazioni).
  * Invia solo uno snapshot compatto (~150–250 token) di `PCState` sanitizzato al modello più economico configurato (`deepseek-flash` / `groq/gpt-oss-20b`) con istruzione rigida: rispondi `NO_OP` salvo motivo concreto; se genera una frase, viene letta via Edge+PDA.

### Criteri di verifica — Fase 1
* `uv run python -m uno.core.test_orchestrator` (offline `assert`): priorità EventBus, blocco DND fullscreen/mic, cooldown, rilascio differito, privacy masking titoli finestra, whitelist notifiche, cap giornaliero `NO_OP`, bypass DND per `/chiedi` Android, shutdown pulito.
* **Test reale Windows:**
  * Aprire un video/gioco fullscreen + far scadere un timer o simulare una notifica in whitelist → UNO tace; uscire dal fullscreen → annuncio immediato via Edge+PDA.
  * Verificare nei log che con UNO acceso a riposo il consumo token e le aperture Live siano **0**.
  * Verificare l'app Android (`/ping`, `/chiedi` voce e testo, `/leggi`) senza alcuna modifica all'APK.

---

## Fase 2 — Voce Continua: WebRTC AEC + Wake-Word Locale + Barge-In Anti-Eco

**Obiettivo:** parlare a UNO e interromperlo a voce senza cuffie, usando inizialmente un modello ONNX pronto (*"Hey Jarvis"*) e pre-scaldando Gemini Live non appena scatta il wake-word.

> [!NOTE]
> Poiché lo script del test AEC del 13/11 non è incluso nel repo, la Fase 2 parte da un'implementazione pulita di `livekit.rtc.AudioProcessingModule` con uno script dedicato di calibrazione (`calibra_aec.py`). Se dovessi ritrovare quei parametri, li incolliamo subito in `config.py`.

### Step 2.1 — Audio Pipeline a 10 ms e WebRTC AEC (`uno/audio/aec.py`, evoluzione [tts.py](../../uno/audio/tts.py), [vad.py](../../uno/audio/vad.py), [earcon.py](../../uno/audio/earcon.py))
* **Unified Callback Output ([tts.py](../../uno/audio/tts.py) + [earcon.py](../../uno/audio/earcon.py)):**
  * Convertire l'`OutputStream` a 24 kHz da `stream.write(0.1s)` bloccante a **callback-driven con ring buffer** (`blocksize=240` = 10 ms esatti @ 24 kHz).
  * Ogni frame di 10 ms riprodotto (inclusi earcon se mixati sullo stesso stream) viene ricampionato `24 kHz → 16 kHz` (160 campioni, filtro polyphase leggero 3:2 in `numpy`) e passato a `aec.feed_reverse(frame_10ms)` insieme al timestamp DAC PortAudio.
  * Vantaggio collaterale: lo svuotamento del ring buffer su barge-in interrompe l'audio entro **< 20 ms** (contro i ~100 ms attuali).
* **`uno/audio/aec.py`:**
  * Wrapper su `livekit.rtc.AudioProcessingModule` (echo cancellation + noise suppression + high-pass filter) su frame esatti da **10 ms (160 campioni int16 @ 16 kHz)**.
  * Calcolo continuo/calibrabile di `stream_delay_ms` dai timestamp PortAudio (`outputBufferDacTime - inputBufferAdcTime` + `AEC_DELAY_OFFSET_MS` in `config.py`).
  * Flag `AEC_ENABLED = True` in `config.py` con fallback trasparente (pass-through) se `livekit` non è disponibile o in caso di errore.
* **Evoluzione [vad.py](../../uno/audio/vad.py):**
  * `InputStream` a `16000 Hz`, `blocksize=160` (10 ms).
  * Pipeline per ogni frame: `raw_10ms -> aec.process_stream -> ring_prebuffer` + accumulo in blocchi da `512` campioni (32 ms) per Silero VAD e `1280` campioni (80 ms) per il wake-word.
* **Utility `uno/audio/calibra_aec.py`:** script standalone che riproduce una frase di UNO dagli altoparlanti, misura dBFS residuo e falsi positivi Silero a diversi valori di `stream_delay_ms`, stampando il valore ottimale per `config.py`.

### Step 2.2 — Wake-Word Locale ONNX + Pre-Warm Live (`uno/audio/wakeword.py`)
* Inferenza su `onnxruntime` puro (già in [pyproject.toml](../../pyproject.toml), **mai** `tflite-runtime`):
  * Catena 3 modelli stile openWakeWord (`melspectrogram.onnx` → `embedding_model.onnx` → `<wakeword>.onnx`).
  * Modello iniziale pronto per validazione: `hey_jarvis_v0.1.onnx` scaricato in `uno/audio/models/` (gitignored o piccolo asset locale).
  * Costanti in `config.py`: `WAKEWORD_ENABLED`, `WAKEWORD_MODEL_PATH`, `WAKEWORD_THRESHOLD`, `WAKEWORD_COOLDOWN_SECONDS` → quando addestreremo il modello italiano (*"Ehi Uno"*), basterà cambiare un path in `config.py`.
* **Flusso su rilevamento (`WAKEWORD_DETECTED`):**
  1. Pubblica `Event(USER_VOICE, "wakeword_triggered")` sul bus.
  2. **Pre-warm immediato di Gemini Live:** l'Orchestratore avvia subito in background `live.prepara()` **mentre stai ancora pronunciando il comando**, azzerando la latenza di apertura sessione sul primo turno.
  3. Parte earcon `"ascolto"` + registrazione Silero VAD (mantenendo `F8` / `Ctrl+Alt+Spazio` come fallback istantaneo).

### Step 2.3 — Barge-In Locale Post-AEC
* Durante lo stato `SPEAKING`, Silero VAD resta attivo sul flusso **post-AEC**:
  * Se rileva voce reale sopra soglia conservativa (`BARGE_IN_VAD_THRESHOLD = 0.75`) per almeno `BARGE_IN_MIN_FRAMES = 4` blocchi consecutivi (~128 ms, filtra colpi/click):
    1. Pubblica `Event(CRITICAL_STOP, "barge_in")`.
    2. Svuota immediatamente il ring buffer TTS e cancella il turno Live/Classico in corso.
    3. Passa direttamente a `LISTENING` iniettando il **pre-buffer audio post-AEC** degli ultimi ~300 ms, così le prime sillabe dell'interruzione non vanno perse.

### Criteri di verifica — Fase 2
* `uv run python -m uno.audio.test_aec_pipeline` (offline `assert`): framing 10 ms, resampling 24→16 kHz, catena `aec -> wakeword -> vad`, trigger barge-in e conservazione pre-buffer.
* **Test reale Windows (su altoparlanti, senza cuffie):**
  * Calibrazione con `uv run python -m uno.audio.calibra_aec`: 0 auto-attivazioni wake-word/barge-in mentre UNO parla.
  * Pronunciare *"Hey Jarvis, ..."* → attivazione affidabile, Live già pronto a fine frase.
  * Interrompere UNO a voce a metà risposta → stop audio `< 500 ms` e ascolto pulito della nuova frase.

---

## Fase 3 — Sicurezza Deterministica, Terminale 3-Tier, Dual-LLM Lettore e Worker Asincrono

**Obiettivo:** dare a UNO capacità operative sul terminale e task lunghi in background con difese anti-injection e anti-esfiltrazione imposte interamente in Python.

### Step 3.1 — Dispatcher Unico dei Tool e Taint Tracking Completo (`uno/tools/dispatcher.py`, `uno/core/security.py`)
* Estrarre un unico dispatcher dei tool (`uno/tools/dispatcher.py`) usato sia da [groq_client.py](../../uno/llm/groq_client.py) sia da [live.py](../../uno/llm/live.py) (eliminando l'import incrociato di `_esegui_tool`).
* **Taint Tracking rigoroso su `TurnContext`:**
  * Ogni tool dichiara metadati: `reads_untrusted: bool`, `mutates_system: bool`, `outbound_network: bool`.
  * Appena viene eseguito un tool con `reads_untrusted=True` (`search_web`, `leggi_pagina`, `pc(appunti|schermo)`, lettura file, notifiche, e in Fase 4 `ui_control`/`browser_cdp`), `turn.tainted = True`.
  * Quando `turn.tainted == True`:
    * Qualsiasi tool `mutates_system=True` (shell Tier 1, scritture/spostamenti/eliminazioni file, `open_url`, azioni UI/browser) è bloccato dal dispatcher e convertito obbligatoriamente in richiesta **WYHIWR** con badge `CONTESTO ESTERNO NON FIDATO`.
    * **Anti-esfiltrazione su tool `outbound_network=True`** (`search_web`, `leggi_pagina`, `wolfram_alpha`, `open_url`):
      * `open_url` richiede sempre WYHIWR se `tainted=True` (mostrando l'URL letterale completo).
      * Su `search_web` / `leggi_pagina` / `wolfram_alpha`: controllo deterministico che blocca query/URL contenenti frammenti sensibili (fatti di `memoria.json`, segreti `.env`, porzioni di file locali letti nello stesso turno) + limite di lunghezza query (`<= 200` char) + cap max 2 chiamate outbound per turno tainted.

### Step 3.2 — Conferme WYHIWR (*What You Hear Is What Runs*) con Mini-Popup + TTS Diretto
* **Registro `PendingAction` in `uno/core/security.py`:**
  * Ogni azione che richiede conferma genera:
    * `literal_summary`: stringa deterministica generata **solo da Python** (es. `"Eseguire comando: winget install VideoLAN.VLC"` oppure `"Scrivere ~/Documenti/appunti.txt"`).
    * `sha256_hash`: hash canonico di `(tool_name, canonical_json(args))`.
    * `expires_at`: TTL **60 secondi** (`CONFERMA_WYHIWR_TTL = 60`).
    * `tainted_warning`: booleano.
* **Esecuzione anti-parafrasi (come confermato):**
  1. Quando un tool restituisce una `PendingAction`, il dispatcher **non lascia che l'LLM riformuli la richiesta**: pubblica `WYHIWR_REQUEST` sull'EventBus e chiude il turno corrente.
  2. **[status_ui.py](../../uno/ui/status_ui.py) (main thread):** apre un **mini-popup compatto topmost** (accanto al pallino) con il comando/percorso letterale, eventuale avviso rosso *"Dati esterni nel turno"*, barra/countdown 60s e pulsanti `[Conferma]` / `[Consenti sempre]` (per binari shell puliti) / `[Annulla]`.
  3. **Lettura letterale da Python via Edge TTS + PDA:** Python pronuncia direttamente `"Confermi di <literal_summary>?"` (con prefisso di avviso se `tainted`).
  4. **Conferma dell'utente:** accettata solo se entro 60s, con verifica SHA-256 intatto, tramite **click sul popup** oppure **risposta vocale esplicita** (`_SI` senza `_NO`) nel turno utente successivo. Il modello non ha alcun modo di auto-confermare. Con `[Consenti sempre]`, il binario viene salvato in `uno/data/shell_allow.json` (gitignored, valido solo a `tainted=False` e mai sopra blacklist/Tier 2).
  5. **Compatibilità Android (`server.py`):** se la richiesta nasce da `/chiedi`, il testo letterale WYHIWR viene inviato direttamente nell'NDJSON al telefono (senza parafrasi LLM) e confermabile nel messaggio successivo.
* Unificare anche la conferma esistente di [file_e_python.py](../../uno/tools/file_e_python.py) su questo stesso meccanismo WYHIWR.

### Step 3.3 — Terminale Controllato 3-Tier (`uno/tools/shell.py`)
* Esecuzione **esclusivamente** con `asyncio.create_subprocess_exec(*argv)` (`shell=False` obbligatorio, mai stringhe shell, mai metacaratteri shell).
* **`tainted` come interruttore principale:** in turni puliti (`tainted=False`), i comandi operativi reversibili in allowlist base o in `uno/data/shell_allow.json` (es. `ffmpeg`, `git add/commit/pull`, `uv`) eseguono senza popup; se `tainted=True`, **qualsiasi** mutazione scala obbligatoriamente a **WYHIWR**.
* Classificatore in `uno/core/security.py`:
  * **Tier 0 (Read-only libero):** ispezioni preferibilmente in Python (`psutil`, `socket`, `pathlib`) + allowlist stretta di binari/subcomandi (`winget search/list/show`, `git status/log/diff/branch`, `ipconfig`, `ping`, `where`, `uv pip list`, `python --version`) con validazione argomenti e rifiuto flag di scrittura/output.
  * **Tier 1 (Mutazione con WYHIWR o `shell_allow.json`):** azioni distruttive/esterne (`git push --force`, `git reset --hard`, `git clean -fd`, `winget install/upgrade`, cancellazioni) sempre in WYHIWR anche a `tainted=False`; binari operativi nuovi fuori lista propongono WYHIWR con `[Conferma]` / `[Consenti sempre]` / `[Annulla]`; qualsiasi argomento passa sempre la verifica blacklist percorsi.
  * **Tier 2 (Divieto assoluto, mai eseguibile):** `powershell`, `pwsh`, `cmd`, `bash`, `sh`, `wsl`, `mshta`, `wscript`, `cscript`, `reg`, `regedit`, `bcdedit`, `diskpart`, `format`, `net`, `sc`, `schtasks`, `certutil`, `bitsadmin`, flag `-Command`/`-EncodedCommand`/`/c`, cancellazioni ricorsive, download+esecuzione, qualsiasi argomento su percorsi in blacklist.

### Step 3.4 — Dual-LLM Lettore Isolato (`uno/llm/reader.py`)
* Funzione `riassumi_non_fidato(testo, domanda="", fonte="esterno")`:
  * Invoca modello economico configurabile (`READER_MODEL`, es. `deepseek-flash` o `groq/gpt-oss-20b`) con **`tools=[]` obbligatorio**.
  * System prompt minimale orientato a estrarre solo fatti utili alla domanda, ignorando qualsiasi istruzione presente nei dati.
  * Integrato nel dispatcher per `leggi_pagina`, risultati lunghi `search_web`, notifiche multi-riga, `pc(appunti)` lunghi, e pronto per `browser_cdp` (Fase 4).

### Step 3.5 — Worker Asincrono in Background (`uno/agent/worker.py`)
* Gestisce esecuzioni lente (`> 2s`) di `shell.py` e `file_e_python.python` senza congelare la conversazione vocale:
  * Cap concorrenza (`WORKER_MAX_CONCURRENT = 2`), cap giornaliero esecuzioni configurabile, timeout duro, cattura `stdout`/`stderr` troncata e passata dal redactor.
  * Se un comando supera la soglia rapida (es. 2s) o è marcato asincrono, ritorna subito al modello `"Operazione avviata in background (id=...)"`.
  * A completamento / errore / bivio, pubblica `Event(WORKER_RESULT, ...)` sull'EventBus → annunciato via Edge+PDA rispettando DND.
  * Espone azioni leggere `stato` e `annulla` sui task attivi.

* **Integrazione mirata con `gemini-3.8-live` (da verificare su Developer API `v1beta`):**
  * **Risposte tool strutturate:** in [live.py](../../uno/llm/live.py#L151-L152) inviare `{"status": "ok"|"error"|"blocked"|"pending_confirmation", "retryable": False, "result": ...}` così `3.8-live` non ritenta in loop tool bloccati da sicurezza/WYHIWR/Tier 2.
  * **Tool call asincrone non-bloccanti:** quando un tool viene delegato al Worker asincrono, non bloccare `session.receive()`, sfruttando il *polite interruption* di `3.8-live` per consegnare l'esito senza sovrapporsi alla voce dell'utente.
  * **`custom_vocabulary` in `input_audio_transcription`:** aggiungere un vocabolario configurabile in [config.py](../../uno/config.py) con termini propri/tecnici (*Ciacio, Uno, Fluent, Tailscale, uv*, ecc.) se supportato su `v1beta`.

### Criteri di verifica — Fase 3
* Suite avversariale offline `uv run python -m uno.core.test_security_adversarial` (`assert`):
  * Tentativi di iniezione argomenti (`;`, `&&`, `|`, `powershell -enc`, `cmd /c`) → tutti respinti (Tier 2).
  * Path traversal e symlink verso `.env`, `~/.ssh`, `Chrome/User Data`, `%APPDATA%` → bloccati su `shell`, `file`, `python`.
  * Blocco automatico di mutazioni ed esfiltrazione su `turn.tainted=True`.
  * Verifica WYHIWR: hash SHA-256 invalidato se cambiano gli argomenti, scadenza dopo 60s, auto-conferma LLM impossibile, stringa generata da Python e mai alterata.
  * Verifica che `reader.py` invii sempre `tools=[]`.
  * Verifica Worker asincrono: task da 4s eseguito in background mentre il bus gestisce un altro evento vocale, poi notifica finale.

---

## Fase 4 — Mani su App Desktop (UI Automation) e Browser Isolato (CDP) — Solo su Richiesta

**Obiettivo:** interazione fisica mirata con app desktop native e pagine web **esclusivamente su comando esplicito dell'utente**, senza mai toccare il profilo browser personale.

### Step 4.1 — Windows UI Automation su Worker COM Dedicato (`uno/tools/ui_control.py`)
* Singolo thread worker persistente dedicato (`uno-com-ui`) inizializzato con `CoInitializeEx` all'avvio e `CoUninitialize` allo shutdown (evita freeze/errori COM nei thread pool di `asyncio`).
* Unico tool compatto `ui_control(azione, ...)`:
  * **Lettura selettiva (`inspect_window`, `find_elements`):** legge solo controlli interattivi visibili (`Button`, `Edit`, `MenuItem`, `TabItem`, cap nodi/profondità), scarta app sensibili/blacklist (password manager, UAC, browser personale non-CDP) e imposta `turn.tainted = True`.
  * **Azioni mirate (`focus`, `click`, `type_text`, `shortcut`):** conferme **WYHIWR obbligatorie** (mini-popup + lettura letterale) per azioni irreversibili (invio, eliminazione, conferma form/acquisti) e per qualsiasi azione di scrittura/click se `turn.tainted == True`.

### Step 4.2 — Browser Isolato via Chrome DevTools Protocol (`uno/tools/browser_cdp.py`)
* **Avvio esclusivamente su richiesta** (nessun browser aperto in background a riposo):
  * Lancia Chrome o Edge con flag vincolanti:
    * `--user-data-dir=<uno/data/browser_cdp_profile>` (con `assert` che vieta categoricamente le cartelle profilo utente standard di Chrome/Edge).
    * `--remote-debugging-port=<porta_effimera>` e `--remote-debugging-address=127.0.0.1` (mai `0.0.0.0`, mai esposto su Tailscale).
    * `--no-first-run`, `--no-default-browser-check`.
  * Chiusura pulita del browser su comando (`browser("close")`), dopo timeout di inattività (es. 15 min) o allo shutdown di UNO.
* **Client CDP leggero (`websockets` + HTTP stdlib su `127.0.0.1`):**
  * Unico tool `browser(azione, ...)`: `open`, `read`, `click`, `type`, `scroll`, `close`.
  * `read` estrae testo/elementi interattivi della pagina, li passa **obbligatoriamente** da `uno/llm/reader.py` (`tools=[]`) e imposta `turn.tainted = True`.
  * `click` / `type` su form/submit/login/conferme passano sempre da **WYHIWR**.

### Criteri di verifica — Fase 4
* `uv run python -m uno.tools.test_browser_cdp_security` (offline `assert`): verifica flag di lancio (`127.0.0.1` esclusivo, `--user-data-dir` isolato, rifiuto profili personali), `turn.tainted=True` dopo `read`, passaggio forzato da `reader.py`.
* `uv run python -m uno.tools.test_ui_control` (offline `assert`): verifica singolo thread COM, blocco finestre sensibili, trigger WYHIWR su azioni irreversibili.
* **Test E2E reale Windows:** richiesta vocale esplicita di aprire una pagina nel browser isolato → verifica assenza cookie/sessioni personali → lettura riassunta via `reader.py` → conferma WYHIWR su azione → chiusura pulita.

---

## Mappa dei File (Nuovi vs Modificati vs Intatti)

### File nuovi previsti
* **Fase 0:** `uno/core/security.py`, `uno/core/test_security.py`
* **Fase 1:** `uno/core/events.py`, `uno/core/orchestrator.py`, `uno/core/policy.py`, `uno/core/test_orchestrator.py`, `uno/daemon/context_watcher.py`, `uno/daemon/notifications.py`, `uno/daemon/file_watcher.py`
* **Fase 2:** `uno/audio/aec.py`, `uno/audio/wakeword.py`, `uno/audio/calibra_aec.py`, `uno/audio/test_aec_pipeline.py`
* **Fase 3:** `uno/tools/dispatcher.py`, `uno/tools/shell.py`, `uno/llm/reader.py`, `uno/agent/worker.py`, `uno/core/test_security_adversarial.py`
* **Fase 4:** `uno/tools/ui_control.py`, `uno/tools/browser_cdp.py`, `uno/tools/test_ui_control.py`, `uno/tools/test_browser_cdp_security.py`

### File esistenti modificati (in modo mirato)
* [uno/config.py](../../uno/config.py): nuove costanti di configurazione per fase (whitelist notifiche/cartelle, flag Gatekeeper `NO_OP`, parametri AEC/wake-word, allowlist shell, timeout CDP).
* [uno/main.py](../../uno/main.py) e [uno/core/state.py](../../uno/core/state.py): riscrittura del core orchestratore in Fase 1.
* [uno/ui/status_ui.py](../../uno/ui/status_ui.py): shutdown pulito (Fase 1) + mini-popup WYHIWR (Fase 3).
* [uno/tools/file_e_python.py](../../uno/tools/file_e_python.py) e [uno/tools/python_runner.py](../../uno/tools/python_runner.py): blacklist + blocco rete (Fase 0), migrazione a WYHIWR (Fase 3).
* [uno/tools/tools.py](../../uno/tools/tools.py): `open_app`/`psutil`/clipboard Win32 (Fase 0), `promemoria` su EventBus (Fase 1), registrazione nuovi tool (Fasi 3–4).
* [uno/llm/apprendimento.py](../../uno/llm/apprendimento.py): esclusione turni `tainted` (Fase 0).
* [uno/logging_setup.py](../../uno/logging_setup.py): redactor segreti/percorsi (Fase 0).
* [uno/server.py](../../uno/server.py): bridge verso Orchestratore (Fase 1) e relay WYHIWR (Fase 3), API HTTP invariata.
* [uno/audio/vad.py](../../uno/audio/vad.py), [uno/audio/tts.py](../../uno/audio/tts.py), [uno/audio/earcon.py](../../uno/audio/earcon.py): callback ring-buffer 10 ms + AEC + barge-in (Fase 2).
* [uno/llm/live.py](../../uno/llm/live.py) e [uno/llm/groq_client.py](../../uno/llm/groq_client.py): uso `dispatcher.py` comune + chiusura idle Live (Fasi 1 e 3).
* [pyproject.toml](../../pyproject.toml): aggiunta dipendenze minime fase per fase.

### File preservati intatti
* `android/` (intera app Android)
* [uno/text_processing.py](../../uno/text_processing.py), [uno/llm/history.py](../../uno/llm/history.py), [uno/llm/pensa.py](../../uno/llm/pensa.py), [uno/audio/whisper.py](../../uno/audio/whisper.py), [uno/audio/pcm.py](../../uno/audio/pcm.py), [uno/providers.py](../../uno/providers.py).

---

## Configurazione rapida da personalizzare prima di attivare Fase 1 / Fase 2
Quando implementeremo Fase 1 e Fase 2, troverai in [uno/config.py](../../uno/config.py) questi blocchi pronti da compilare:
* `NOTIFICATIONS_WHITELIST`: lista di app consentite (es. WhatsApp, Telegram, Mail, Discord — default `[]`).
* `WATCHED_DIRS`: cartelle osservate per file completati (es. `["Download"]` — default `[]`).
* `GATEKEEPER_ENABLED = False`, `GATEKEEPER_MAX_PER_DAY = 12`.
* `WAKEWORD_MODEL_PATH` (inizialmente `hey_jarvis_v0.1.onnx`, poi swap 1-riga col modello *"Ehi Uno"*).

---

## Note Operative e Accorgimenti di Implementazione

* **Fase 0 (`open_app` e `python_runner.py`):**
  * Per eseguibili preferire `subprocess.Popen([resolved], shell=False)` con validazione dell'estensione rispetto a `os.startfile` (che apre qualsiasi estensione o script associato a Windows).
  * In `python_runner.py`, verificare che l'audit hook blocchi già anche `ctypes` e `subprocess` oltre a `socket.*` e `urllib.Request`.
* **Fase 1 (`wpndatabase.db` e rollout):**
  * Nel fallback notifiche su `wpndatabase.db`, copiare insieme tutti e tre i file SQLite WAL (`wpndatabase.db`, `-wal`, `-shm`) per non leggere dati stantii.
  * A livello operativo, validare prima sul campo il core minimo (EventBus + Orchestrator + Live on-demand + DND base + shutdown pulito) prima di dedicare tempo a `notifications`, `file_watcher` e Gatekeeper.
* **Fase 2 (WebRTC AEC su Windows):**
  * Mettere in conto possibile clock drift/jitter tra `InputStream` e `OutputStream` PortAudio su dispositivi separati o backend MME/DirectSound (preferire WASAPI dove stabile).
  * Tenere presente che il reverse stream del solo playback di UNO cancella la voce di UNO (ottimo per barge-in), ma non l'audio di altre app di sistema (YouTube, Spotify, giochi).
* **Fase 3 (Anti-esfiltrazione):**
  * Tarare il filtro deterministico su `search_web` / `leggi_pagina` su segreti `.env`, token ad alta entropia e blocchi lunghi di file locali letti nel turno, evitando il match su parole corte/comuni di `memoria.json` per prevenire falsi positivi.

---

## Integrazioni & Migliorie Future (da `fix_pre_fase_3_e_idee_da_integrare_in_uno_3_0.md`)

Elementi non ancora implementati (esclusi quelli già inclusi nel Blocco A/B di Fase 3 come disaccoppiamento callback audio, `earcon` nel ring buffer, fix timeout/idle `live.py`, reset taint, `apprendimento.flush_sincrono()` e metriche `LATENZA` streaming):

* **Backend WASAPI esplicito su Windows (`uno/audio/vad.py`, `uno/audio/tts.py`):**
  * Da applicare solo se durante la calibrazione reale con `calibra_aec.py` il valore `AEC_DELAY_OFFSET_MS` oscilla tra un avvio e l'altro a causa di MME/DirectSound: selezionare esplicitamente l'host API Windows WASAPI (`sd.query_hostapis()`) con fallback al device di default.
* **Client MCP (Model Context Protocol) in `uno/tools/dispatcher.py`:**
  * Integrare l'SDK Python ufficiale `mcp` sopra il registro tool predisposto in Fase 3, per scoprire e collegare server MCP esterni (Calendar, Gmail, GitHub, ecc.) senza scrivere tool a mano.
  * Ogni tool MCP scoperto viene registrato con metadati conservativi di default (`reads_untrusted=True`, `mutates_system=True`, `outbound_network=True`), restando soggetto a Taint Tracking, `reader.py` e conferme WYHIWR.
* **Fase 4 Browser — Playwright MCP + Accessibility Tree (alternativa a `browser_cdp.py` da zero):**
  * Valutare `microsoft/playwright-mcp` al posto di un client CDP scritto a mano (`websockets` + gestione DOM), sfruttando l'**Accessibility Tree** (pattern `browser-use`) invece di HTML grezzo o screenshot continui.
  * Vincoli invariati: lancio con `--user-data-dir=<uno/data/browser_cdp_profile>` (profilo isolato), output lettura sempre filtrato da `uno/llm/reader.py` (`tools=[]`), `turno_tainted = True` e azioni click/digitazione tramite WYHIWR.
* **Memoria a due livelli — Archivio locale SQLite FTS5 (`uno/data/archivio.db`):**
  * Affiancare a `memoria.json` (riservato ai ~50–80 fatti stabili in `SYSTEM_PROMPT`) un archivio storico full-text su `sqlite3` FTS5 (stdlib Python, 0 VRAM, 0 token fissi) interrogabile dal modello via `memoria("cerca", query=...)`.
* **Turn-taking & Endpointing adattivo (pattern Pipecat / LiveKit Agents):**
  * Distinguere le pause di esitazione dalla fine reale della frase e gestire interruzioni brevi (*"sì"*, *"ok"*, *"continua"*) senza resettare l'intera conversazione.


