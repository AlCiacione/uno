# UNO

Assistente vocale personale per Windows 11, in italiano. Si attiva con una
scorciatoia da tastiera (`Ctrl+Alt+Spazio` o `F8`) o wake-word (`Hey Jarvis`),
ascolta, risponde a voce con una personalita' precisa (un socio un po' sarcastico)
e puo' usare strumenti: meteo, ricerca web, calcolo, file, script Python,
promemoria, controllo del PC. Ricorda cio' che impara su di te.

Il progetto e' personale: non c'e' un installer. Il codice Python e' in `uno/`.

## Come funziona

```
Ctrl+Alt+Spazio / F8 / "Hey Jarvis" -> conversazione fluida accesa/spenta
        |
   microfono -> AEC WebRTC (livekit) -> VAD Silero (streaming 10 ms)
        |
        +-- Gemini 4 Live (gemini-4-live): audio in, audio out, tool calling
        |
   effetto PDA in streaming (comb + EQ) -> ring buffer -> altoparlanti
```

Per gli annunci proattivi (promemoria, watcher) usa Edge TTS
(`it-IT-IsabellaNeural`) + effetto PDA a 0 token (con ripiego offline SAPI).

## Modelli

- **Voce / Live**: `gemini-4-live` (`LIVE_THINKING = "minimal"`, voce `Aoede`).
  Richiede `GEMINI_API_KEY`.
- **Ragionamento / Vision / Memoria**: `deepseek-flash` (DeepSeek V4.1 Flash)
  per `pensaci_bene` (con ripiego su `gemini-4-hydrogen`), descrizione schermo
  (`pc("schermo")`) e apprendimento memoria in background.

## Strumenti

- **meteo**: Open-Meteo, senza chiave.
- **ricerca web** e **leggi pagina**: Tavily (ricerca ed estrazione del testo).
- **calcolo**: espressioni aritmetiche valutate in locale; **Wolfram Alpha**
  per il resto.
- **app e URL**: apre programmi e siti sul PC.
- **file**: elenca, cerca, legge, scrive, sposta, copia. Dentro la sandbox e'
  libero; fuori chiede conferma (vedi Sicurezza).
- **python**: script in un ambiente temporaneo di `uv`, con `numpy` e
  `matplotlib` (i grafici si aprono sul PC).
- **promemoria**: timer, oppure avviso quando un programma termina.
- **pc**: tasti multimediali e volume, lettura degli appunti, descrizione dello
  schermo (screenshot inviato a DeepSeek).
- **memoria**: fatti su di te, iniettati nel prompt. Oltre al comando
  esplicito "ricorda", a conversazione ferma (dopo 90 secondi di silenzio) un
  modello rilegge i turni e salva solo cio' che sembra durevole.
- **pensaci_bene**: problemi difficili a DeepSeek col ragionamento acceso, poi
  a Gemini 4 Hydrogen, con tetti giornalieri.

## Installazione

Requisiti: Windows 10 o 11, microfono e altoparlanti,
[uv](https://docs.astral.sh/uv/). Python 3.12 viene gestito da `uv`
(`.python-version`).

```bash
uv sync
```

Crea un file `.env` nella cartella del progetto (non versionato) con le chiavi
che ti servono, poi avvia:

```bash
uv run uno-2-0
```

Una seconda istanza si chiude da sola: un solo UNO alla volta.

## Configurazione

### File `.env`

| Variabile | Serve per | Obbligatoria |
|---|---|---|
| `GEMINI_API_KEY` | motore voce Gemini 4 Live e ripiego `pensaci_bene` | si' |
| `DEEPSEEK_API_KEY` | `pensaci_bene`, visione schermo e apprendimento memoria | consigliata |
| `TAVILY_API_KEY` | ricerca web e lettura pagine | no |
| `WOLFRAM_APP_ID` | Wolfram Alpha | no |

Le chiavi non vanno mai nel codice o nel repository.

### `uno/config.py`

Tutte le costanti regolabili stanno qui, con commenti in italiano. Le piu'
utili:

- `LIVE_MODEL`, `LIVE_THINKING`, `LIVE_VOCE`: modello e voce di Gemini Live.
- `DEEPSEEK_MODEL`, `PENSA_MODEL`: modelli di ragionamento, vision e memoria.
- `EDGE_VOICE`, `EDGE_RATE`, `EDGE_PITCH`, `DSP_*`: voce e timbro PDA.
- `HOTKEY_PRIMARY`, `HOTKEY_SECONDARY`, `CONVERSAZIONE_SILENZIO`: scorciatoie e
  durata della conversazione fluida.
- `DA_ELIMINARE_DIR`: dove finiscono i file "eliminati" fuori dalla sandbox.
- `NOTIFICATIONS_WHITELIST`, `WATCHED_DIRS`: watcher proattivi (vuoti = spenti).
- `SYSTEM_PROMPT`: la personalita' di Uno (in inglese, per risparmiare token).

## Test

Suite `pytest` in `tests/`:

```bash
uv run pytest -m "not network and not slow" -v   # suite offline veloce
uv run pytest -m slow -v                         # runner python + uv + matplotlib
uv run pytest -m network -v                      # Edge TTS + SAPI (richiede rete)
```

## Struttura delle cartelle

```
uno/
  main.py              avvio, hotkey e lifecycle
  config.py            costanti e system prompt
  providers.py         client DeepSeek (OpenAI-compatibile)
  logging_setup.py     log in uno/logs/ (con redactor segreti)
  core/
    events.py          EventBus a priorita'
    orchestrator.py    Orchestrator asyncio (thread uno-core)
    policy.py          DND, cooldown, coda differita, gatekeeper
    security.py        blacklist percorsi e redactor log
    state.py           stato condiviso tra thread
  daemon/
    context_watcher.py finestra attiva, fullscreen, mic, risorse
    file_watcher.py    cartelle osservate
    notifications.py   notifiche Windows (whitelist rigida)
  llm/
    live.py            motore Gemini 4 Live
    pensa.py           tool pensaci_bene
    history.py         cronologia della conversazione
    apprendimento.py   memoria che impara da sola
  tools/
    dispatcher.py      dispatch unico e taint gating
    tools.py           meteo, ricerca, calcolo, Wolfram, app, promemoria, pc, memoria
    file_e_python.py   tool file, python, conferma
    python_runner.py   esecuzione degli script con audit hook
  audio/
    aec.py             cancellazione eco WebRTC (livekit)
    calibra_aec.py     calibrazione ritardo AEC
    pcm.py             conversioni PCM
    vad.py             microfono, VAD Silero (ONNX), barge-in
    wakeword.py        wake-word Hey Jarvis (ONNX)
    tts.py             Edge TTS, SAPI di riserva, ring buffer 10 ms, effetto PDA
    earcon.py          suoni di interfaccia
  ui/status_ui.py      pallino di stato (Tkinter)
  sandbox/             cartella libera dei tool file e python (creata all'avvio)
  data/                memoria.json, contatori di pensaci_bene (creata all'avvio)
  logs/                log di debug e delle conversazioni (creata all'avvio)
tests/                 suite pytest
```

`uno/sandbox`, `uno/data` e `uno/logs` non sono versionati.

## Sicurezza e privacy

**File.** Dentro `uno/sandbox/` i tool `file` e `python` lavorano liberamente
quando il turno non e' tainted. Fuori, e solo sotto la cartella utente,
aprire, scrivere, copiare e spostare chiedono conferma: l'operazione parte solo
se l'ultimo messaggio vero di Giacomo dice di si'. Fuori dalla sandbox non si
cancella mai: "elimina" sposta il file in `Desktop\DA ELIMINARE`, da verificare
e svuotare a mano.

**Script Python.** Girano in un ambiente temporaneo di `uv`, con allowlist
minima delle variabili d'ambiente. Un audit hook blocca gli accessi fuori dalla
sandbox senza conferma, le cancellazioni, la rete e l'avvio di programmi.
Installare pacchetti extra (`librerie`) chiede sempre conferma. L'hook protegge
dagli errori del modello, non da codice scritto apposta per aggirarlo.

**Contenuti esterni.** Pagine web, appunti, file letti e descrizione dello
schermo arrivano al modello incorniciati come "non fidati" e marcano la sessione
come tainted: le azioni sensibili chiedono conferma fino a nuova sessione.

**Privacy.** Voce e testi passano da servizi esterni:

- **Google** (Gemini 4 Live, Gemini 4 Hydrogen per `pensaci_bene`).
- **DeepSeek** (`pensaci_bene`, visione schermo e apprendimento memoria).
- **Microsoft (Edge TTS)**: testo degli annunci proattivi.
- **Tavily**, **Open-Meteo**, **Wolfram Alpha**: query web, meteo e calcolo.

Restano in locale: la memoria (`uno/data/memoria.json`) e i log
(`uno/logs/`), che contengono anche il testo delle conversazioni.
