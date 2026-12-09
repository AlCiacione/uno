# UNO

Assistente vocale personale per Windows 11, in italiano. Si attiva con la
wake-word `"Ehi Uno"` oppure con una scorciatoia da tastiera
(`Ctrl+Alt+Spazio` o `F8`), ascolta in streaming, risponde a voce e può usare
strumenti locali e web: meteo, ricerca, calcolo, file, Python, shell,
promemoria, controllo di app Windows e browser isolato. Ricorda ciò che impara
su di te e interviene in modo proattivo rispettando il "non disturbare".

Il progetto è personale: non c'è un installer. Il codice Python è in `uno/`.

## Come funziona

```
"Ehi Uno" / Ctrl+Alt+Spazio / F8 -> conversazione fluida accesa/spenta
        |
   microfono -> AEC WebRTC (livekit) -> VAD Silero + barge-in (streaming 10 ms)
        |
        +-- Gemini 4 Live (gemini-4-live): audio in, audio out, tool calling
        |
   effetto PDA in streaming (comb + EQ) -> ring buffer -> altoparlanti
```

Per gli annunci proattivi (promemoria, notifiche, download, rete/batteria) e le
conferme di sicurezza usa **Edge TTS** (`it-IT-IsabellaNeural`) + effetto PDA a
0 token (con ripiego offline SAPI), con una finestra di 8 secondi per rispondere
subito a voce.

## Modelli

- **Voce / Live:** `gemini-4-live` (`LIVE_THINKING = "minimal"`, voce `Aoede`).
  Richiede `GEMINI_API_KEY`.
- **Ragionamento / Vision / Lettore / Memoria:** `deepseek-flash` (DeepSeek V4.1
  Flash) per `pensaci_bene` (con ripiego su `gemini-4-hydrogen`), descrizione
  schermo (`pc("schermo")`), estrazione sicura di testi non fidati (`reader.py`)
  e apprendimento memoria in background.

## Interfaccia e scorciatoie

- **Indicatore di stato:** bordo luminoso sul margine inferiore dello schermo +
  isola centrale per sottotitoli/stato (`uno/ui/overlay_win32.py`) e icona nella
  tray di Windows (`uno/ui/tray.py`).
- **Popup di conferma (WYHIWR):** per azioni sensibili (file fuori sandbox,
  shell, app, browser) mostra un mini-popup con voce diretta su ciò che sta per
  eseguire.
- **Scorciatoie globali:**
  - `Ctrl+Alt+Spazio` o `F8`: avvia / chiude la conversazione.
  - `Ctrl+Alt+M`: accende / spegne il microfono.
  - `Ctrl+Alt+Esc`: arresto d'emergenza (in alternativa `ferma_uno.bat`).

## Strumenti

- **meteo:** Open-Meteo, senza chiave.
- **ricerca web** e **leggi pagina:** Tavily, filtrati da `reader.py` (Dual-LLM
  isolato senza tool) per ridurre il rischio di prompt injection.
- **calcolo:** espressioni aritmetiche locali + **Wolfram Alpha**.
- **app e URL:** apre programmi (con alias in `config.py`) e siti sul PC.
- **file:** elenca, cerca, legge, scrive, sposta, copia. Libero nella sandbox;
  fuori chiede conferma.
- **python:** esegue script in un ambiente temporaneo `uv` (`numpy`,
  `matplotlib`) con audit hook.
- **shell (3-Tier):** comandi locali controllati (`shell=False`) con allowlist
  base, conferme WYHIWR e memoria di permessi (`uno/data/shell_allow.json`).
- **worker in background:** esegue task lenti in modo asincrono e avvisa a voce
  al completamento.
- **promemoria:** persistenti (`uno/data/promemoria.json`), supportano timer,
  orari (`alle`), ricorrenze (`ogni_giorno`), `rimanda` e fine processo.
- **pc:** tasti multimediali, volume, appunti, descrizione schermo (bloccata su
  app/titoli privati come password manager, banche, incognito).
- **controllo app (UI Automation):** ispeziona e interagisce con finestre
  Windows su richiesta (`uno/tools/ui_control.py`).
- **browser isolato (CDP):** naviga pagine in un profilo Chrome separato
  (`uno/data/browser_cdp_profile`), solo su richiesta (`uno/tools/browser_cdp.py`).
- **memoria:** fatti su di te (`uno/data/memoria.json`), aggiornati anche a
  sessione aperta con backup. Apprende automaticamente dopo 90s di silenzio
  (anche dopo ricerche) salvando solo informazioni durevoli.
- **pensaci_bene:** problemi complessi delegati a DeepSeek (con ragionamento),
  poi a Gemini 4 Hydrogen, con tetti giornalieri.

## Contesto, proattività e "Non disturbare"

- **Contesto PC (`ContextWatcher`):** invia a Live app e attività solo quando
  cambiano (mai il titolo del browser, controllato solo in RAM per parole
  private). Rileva rientro dopo assenza, processi lunghi (`blender`, `matlab`,
  `fluent`), stato rete e batteria bassa.
- **Notifiche e Download:** legge le notifiche Windows per le app in whitelist
  (`WhatsApp`, `Telegram`, `Discord`) raggruppando i burst, e osserva la
  cartella Download.
- **DND (`PolicyEngine`):** si attiva automaticamente in fullscreen, in
  chiamata/mic attivo e nelle fasce orarie (`23:30–08:00`), o manualmente a
  voce/tray. Gli annunci non urgenti vengono accodati e riassunti appena torna
  libero.

## Installazione e avvio

Requisiti: Windows 10 o 11, microfono e altoparlanti,
[uv](https://docs.astral.sh/uv/). Python 3.12 è gestito da `uv`
(`.python-version`).

```powershell
uv sync
```

Crea un file `.env` nella root del progetto (non versionato) con le chiavi, poi
avvia:

```powershell
uv run uno-2-0
```

Altri comandi utili:

```powershell
uv run uno-autostart                 # abilita/disabilita avvio con Windows (usa uno_avvio.pyw)
uv run python -m uno.metriche        # riepilogo latenze, eventi e consumi
uv run python -m uno.audio.calibra_aec  # calibra il ritardo dell'AEC
```

Una seconda istanza si chiude da sola: un solo UNO alla volta. Un watchdog
interno controlla il blocco del thread principale (30s).

## Configurazione

### File `.env`

| Variabile | Serve per | Obbligatoria |
|---|---|---|
| `GEMINI_API_KEY` | motore voce Gemini 4 Live e ripiego `pensaci_bene` | sì |
| `DEEPSEEK_API_KEY` | `pensaci_bene`, vision schermo, `reader.py`, apprendimento memoria | consigliata |
| `TAVILY_API_KEY` | ricerca web e lettura pagine | no |
| `WOLFRAM_APP_ID` | Wolfram Alpha | no |

Le chiavi non vanno mai nel codice o nel repository.

### `uno/config.py`

Tutte le costanti regolabili sono qui, commentate in italiano:
- **Modelli:** `LIVE_MODEL`, `LIVE_THINKING`, `LIVE_TEMPERATURE`, `LIVE_VOCE`, `DEEPSEEK_MODEL`, `PENSA_MODEL`.
- **Audio / Wake-word:** `WAKEWORD_MODEL_PATH` (`ehi_uno.onnx`), `WAKEWORD_THRESHOLD`, `AEC_*`, `BARGE_IN_*`, `EDGE_*`, `DSP_*`.
- **Scorciatoie / UI:** `HOTKEY_*`, `CONVERSAZIONE_SILENZIO`, `UI_*`.
- **Proattività / DND:** `NOTIFICATIONS_WHITELIST`, `WATCHED_DIRS`, `DND_ORARI`, `CONTEXT_*`, `LONG_PROCESS_WATCH`.
- **Limiti e costi:** `TETTI_GIORNO`, `PREZZI_UNITARI`, `MEMORIA_MAX_FATTI`.
- **Personalità:** `SYSTEM_PROMPT`.

## Test

Suite `pytest` in `tests/`:

```powershell
uv run pytest -m "not network and not slow" -q   # suite offline veloce
uv run pytest -m slow -q                         # runner python + uv + matplotlib
uv run pytest -m network -q                      # Edge TTS + SAPI (richiede rete)
```

## Struttura delle cartelle

```
uno/
  main.py              avvio, hotkey, watchdog e lifecycle
  autostart.py         gestione avvio automatico Windows
  config.py            costanti e system prompt
  costi.py             tetti giornalieri e conteggio consumi
  metriche.py          log strutturato JSONL e report CLI
  providers.py         client DeepSeek (OpenAI-compatibile)
  logging_setup.py     log rotanti in uno/logs/ (con redactor segreti)
  win32.py, fileutil.py  utility Windows e scrittura atomica
  agent/
    worker.py          esecuzione asincrona di task lenti
  core/
    events.py          EventBus a priorità
    orchestrator.py    Orchestrator asyncio (thread uno-core)
    policy.py          DND, cooldown, coda differita e riepiloghi
    security.py        blacklist percorsi, framing nonce, taint, redactor
    state.py           stato condiviso tra thread (AgentPhase, PCState)
  daemon/
    context_watcher.py finestra attiva, fullscreen, mic, processi lunghi, rete/batteria
    file_watcher.py    cartella Download / directory osservate
    notifications.py   notifiche Windows (whitelist + raggruppamento)
  llm/
    live.py            motore Gemini 4 Live
    pensa.py           tool pensaci_bene (DeepSeek + fallback Hydrogen)
    reader.py          Dual-LLM isolato per contenuti non fidati
    apprendimento.py   memoria automatica (anche post-ricerca)
  tools/
    dispatcher.py      dispatch unico, taint gating e WYHIWR
    tools.py           meteo, ricerca, calcolo, Wolfram, app, promemoria, pc, memoria
    file_e_python.py   tool file, python e conferme
    python_runner.py   esecuzione script uv con audit hook
    shell.py           terminale controllato 3-Tier
    ui_control.py      Windows UI Automation (worker COM)
    browser_cdp.py     browser isolato Chrome DevTools Protocol
  audio/
    aec.py, calibra_aec.py  cancellazione eco WebRTC (livekit)
    vad.py, pcm.py     microfono 10 ms, VAD Silero (ONNX), barge-in
    wakeword.py        wake-word "Ehi Uno" (ONNX) + modelli in audio/models/
    tts.py, earcon.py  Edge TTS, SAPI di riserva, ring buffer 10 ms, DSP PDA
  ui/
    overlay_win32.py, disegno.py, vista.py  bordo luminoso + isola
    tray.py            icona e menu nella tray di Windows
    status_ui.py       popup WYHIWR e ponte UI
  sandbox/             cartella libera dei tool (non versionata)
  data/                memoria, promemoria, consumi, profilo browser (non versionata)
  logs/                log di debug, conversazioni, metriche (non versionata)
tests/                 suite pytest
training_wakeword/     script e notebook Colab per addestrare "Ehi Uno"
docs/                  piano fasi A–H, checklist pre-uso e visione
```

## Sicurezza e privacy

- **File:** dentro `uno/sandbox/` i tool `file` e `python` lavorano liberamente
  quando il turno non è tainted. Fuori (solo sotto la cartella utente) aprire,
  scrivere, copiare e spostare chiedono conferma WYHIWR. Fuori dalla sandbox non
  si cancella mai: "elimina" sposta in `Desktop\DA ELIMINARE`.
- **Script Python:** girano in un ambiente temporaneo `uv` con allowlist minima
  di variabili d'ambiente e audit hook (blocca rete, cancellazioni, avvio
  programmi e accessi fuori sandbox senza conferma).
- **Contenuti esterni e taint:** pagine web, appunti, file letti e descrizione
  dello schermo arrivano incorniciati con nonce come non fidati e marcano la
  sessione come tainted: le azioni sensibili richiedono conferma fino a nuova
  sessione e i dati in uscita sono limitati.
- **Privacy schermo e contesto:** il titolo del browser non viene mai inviato al
  modello; screenshot e lettura contesto si bloccano automaticamente su app e
  titoli privati (password manager, banche, incognito, UAC).
- **Servizi esterni:** voce e testi passano da **Google** (Gemini 4 Live /
  Hydrogen), **DeepSeek**, **Microsoft** (Edge TTS per annunci proattivi),
  **Tavily**, **Open-Meteo** e **Wolfram Alpha**. Restano in locale memoria,
  promemoria, consumi, profilo browser isolato e log (`uno/logs/`).
