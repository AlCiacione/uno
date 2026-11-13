# UNO

Assistente vocale personale per Windows, in italiano. Si attiva con una
scorciatoia da tastiera, ascolta, risponde a voce con una personalita' precisa
(un socio un po' sarcastico) e puo' usare strumenti: meteo, ricerca web,
calcolo, file, script Python, promemoria, controllo del PC. Ricorda cio' che
impara su di te e si puo' usare anche da telefono e tablet.

Il progetto e' personale: non c'e' un installer. Il codice Python e' in
`uno/`, l'app Android in `android/`.

## Come funziona

```
Ctrl+Alt+Spazio o F8  ->  conversazione fluida accesa/spenta
        |
   microfono -> VAD Silero (riconosce la fine della frase)
        |
        +-- motore "live":      Gemini Live (un solo modello: audio in, audio out)
        |                        tool via chiamate di funzione
        |                        se non risponde -> ripiego sul motore classico
        |
        +-- motore "classico":  Whisper (Groq) -> LLM in streaming con tool
                                 (DeepSeek, ripiego su Groq) -> frasi
                                 -> Edge TTS (it-IT-IsabellaNeural)
        |
   effetto PDA in streaming (comb + EQ) -> altoparlanti
```

Il motore si sceglie con `MOTORE_VOCE` in `uno/config.py`. Senza
`GEMINI_API_KEY` si usa sempre il classico. La chat scritta (telefono) passa
dallo stesso cervello e condivide la stessa conversazione.

## Motori voce

- **live** (predefinito): Gemini Live con il modello `gemini-3.8-live` e la
  voce `Aoede`. La sessione resta aperta fra un turno e l'altro e si riapre da
  sola se cade. Richiede `GEMINI_API_KEY`.
- **classico**: Whisper large-v3-turbo su Groq per la trascrizione; LLM
  DeepSeek (`deepseek-flash`, ragionamento spento, richiesta doppia: vince la
  prima che risponde) con ripiego su Groq (gpt-oss-120b, poi gpt-oss-20b);
  sintesi con Edge TTS. Senza chiave DeepSeek si usa Groq.

Se il motore live non produce audio, il turno viene rifatto da solo con il
classico. La sintesi Edge ha un ripiego offline sulla voce SAPI di Windows.

## Strumenti

- **meteo**: Open-Meteo, senza chiave.
- **ricerca web** e **leggi pagina**: Tavily (ricerca ed estrazione del testo).
- **calcolo**: espressioni aritmetiche valutate in locale; **Wolfram Alpha**
  per il resto.
- **app e URL**: apre programmi e siti sul PC.
- **file**: elenca, cerca, legge, scrive, sposta, copia. Dentro la sandbox e'
  libero; fuori chiede conferma (vedi Sicurezza).
- **python**: script in un ambiente temporaneo di uv, con numpy e matplotlib
  (i grafici si aprono sul PC).
- **promemoria**: timer, oppure avviso quando un programma termina.
- **pc**: tasti multimediali e volume, lettura degli appunti, descrizione dello
  schermo (screenshot inviato a un modello di visione su Groq).
- **memoria**: fatti su di te, iniettati nel prompt. Oltre al comando
  esplicito "ricorda", a conversazione ferma (dopo 90 secondi di silenzio) un
  modello rilegge i turni e salva solo cio' che sembra durevole.
- **pensaci_bene** (solo motore live): problemi difficili a Gemini 4 Hydrogen,
  poi a DeepSeek col ragionamento acceso, con tetti giornalieri.

Durante i tool lenti (ricerca, meteo, pagine, Wolfram, python, pensaci_bene)
Uno, se non ha ancora detto nulla, dice una battuta d'attesa in carattere
("Ruoto un satellite sopra la zona..."). Col motore live le battute sono
generate una volta con la sua voce e salvate in `uno/data/attese_live/`.

## Installazione

Requisiti: Windows 10 o 11, microfono e altoparlanti,
[uv](https://docs.astral.sh/uv/). Python 3.12 viene gestito da uv
(`.python-version`).

```bash
uv sync
```

Crea un file `.env` nella cartella del progetto (non versionato) con le chiavi
che ti servono, vedi Configurazione. Poi:

```bash
uv run uno-2-0
```

Su Windows si puo' avviare anche con `avvia_uno.vbs`, che lancia senza
finestra `avvia_uno.bat` (che a sua volta esegue `uv run uno-2-0`). Sono file
locali, non nel repository. Una seconda istanza si chiude da sola: un solo
UNO alla volta.

## Configurazione

### File `.env`

| Variabile | Serve per | Obbligatoria |
|---|---|---|
| `GROQ_API_KEY` | trascrizione (Whisper), LLM di riserva, visione dello schermo, apprendimento | si' |
| `DEEPSEEK_API_KEY` | LLM principale del motore classico, ripiego di pensaci_bene | no (senza, si usa Groq) |
| `GEMINI_API_KEY` | motore live e pensaci_bene | no (senza, solo classico) |
| `TAVILY_API_KEY` | ricerca web e lettura pagine | no |
| `WOLFRAM_APP_ID` | Wolfram Alpha | no |
| `UNO_SERVER_TOKEN` | server per telefono e tablet (token condiviso con l'app) | no, ma senza token il server non parte |
| `OPENROUTER_API_KEY` | solo il banco prompt, per confrontare altri modelli | no |

Le chiavi non vanno mai nel codice o nel repository.

### `uno/config.py`

Tutte le costanti regolabili stanno qui, con commenti in italiano. Le piu'
utili:

- `MOTORE_VOCE`: `"live"` o `"classico"`.
- `LLM_PROVIDER`, `DEEPSEEK_DOPPIA`: modello principale del motore classico.
- `LIVE_MODEL`, `LIVE_VOCE`: modello e voce di Gemini Live.
- `EDGE_VOICE`, `EDGE_RATE`, `EDGE_PITCH`, `DSP_*`: voce e timbro PDA.
- `HOTKEY_PRIMARY`, `HOTKEY_SECONDARY`, `CONVERSAZIONE_SILENZIO`: scorciatoie e
  durata della conversazione fluida.
- `DA_ELIMINARE_DIR`: dove finiscono i file "eliminati" fuori dalla sandbox.
- `SYSTEM_PROMPT`: la personalita' di Uno (in inglese, per risparmiare token).

## Uso

- **Ctrl+Alt+Spazio** o **F8** accende la conversazione fluida: Uno ascolta,
  risponde, poi riascolta da solo. Dopo 60 secondi senza parole si spegne. Lo
  stesso tasto, mentre Uno parla, la interrompe e spegne la conversazione.
- Il pallino di stato cambia colore: grigio a riposo, verde mentre ascolta,
  giallo mentre pensa, blu mentre parla.
- Le operazioni che richiedono conferma restano in attesa per 120 secondi. Uno
  le esegue solo se la tua risposta successiva e' un "si'" esplicito.

## App Android

App in `android/`, con un widget 1x1 sulla home: un tocco ascolta, un altro
interrompe. Tenendo premuta l'icona, la scorciatoia "Scrivi" apre la chat
scritta, con la voce facoltativa.

Il PC deve esporre il server (porta 8765, token `UNO_SERVER_TOKEN`). Il server
ascolta su tutte le interfacce di rete: per l'uso fuori casa usa Tailscale,
senza aprire porte sul router.

Compilazione: richiede JDK 21 e Android SDK (piattaforma 36). Indirizzo e token
vanno in `android/uno.properties` (non versionato):

```
uno.url=http://<nome-pc>.<tailnet>.ts.net:8765
uno.token=<UNO_SERVER_TOKEN>
```

```bash
cd android && ./gradlew assembleDebug
```

L'APK esce in `android/app/build/outputs/apk/debug/app-debug.apk`. Sul
telefono: Tailscale attivo, installa l'APK, aggiungi il widget UNO alla home.

## Test

Nessun framework: ogni modulo critico ha un self-check con `assert`, da
eseguire dalla cartella del progetto.

```bash
uv run python -m uno.test_core                     # numeri, chunking, history (offline)
uv run python -m uno.tools.test_tools              # memoria, promemoria (offline)
uv run python -m uno.tools.test_file_e_python      # file, python, conferme (serve uv)
uv run python -m uno.llm.test_groq_client          # retry a meta' stream (offline)
uv run python -m uno.llm.test_apprendimento        # memoria che impara da sola (offline)
uv run python -m uno.llm.test_live                 # motore Live (offline)
uv run python -m uno.audio.test_tts                # coda TTS, voce di riserva (serve rete)
uv run python -m uno.banco_prompt [groq|deepseek]  # system prompt: risposte e tempi (API vere)
```

Il banco prompt consuma quota e accetta anche `openrouter:<modello>`.

## Struttura delle cartelle

```
uno/
  main.py              ciclo di interazione, hotkey, conversazione fluida
  config.py            costanti e system prompt
  providers.py         client OpenAI-compatibili (Groq, DeepSeek, OpenRouter)
  server.py            HTTP per telefono e tablet (/chiedi, /leggi, /ping)
  text_processing.py   testo dell'LLM -> testo per la voce (numeri, unita', frasi)
  logging_setup.py     log in uno/logs/
  banco_prompt.py      confronto di risposte e tempi del system prompt
  core/state.py        stato condiviso
  llm/
    live.py            motore Gemini Live
    pensa.py           tool pensaci_bene
    groq_client.py     motore classico: streaming, tool, ripiego
    history.py         cronologia della conversazione
    apprendimento.py   memoria che impara da sola
  tools/
    tools.py           meteo, ricerca, calcolo, Wolfram, app, promemoria, pc, memoria
    file_e_python.py   tool file, python, conferma
    python_runner.py   esecuzione degli script con audit hook
  audio/
    vad.py             microfono e VAD Silero (ONNX)
    whisper.py         trascrizione via Groq
    tts.py             Edge TTS, voce SAPI di riserva, effetto PDA
    earcon.py          suoni di interfaccia
  ui/status_ui.py      pallino di stato (Tkinter)
  sandbox/             cartella libera dei tool file e python (creata all'avvio)
  data/                memoria.json, contatori di pensaci_bene (creata all'avvio)
  logs/                log di debug e delle conversazioni (creata all'avvio)
android/               app Android (widget, chat scritta)
```

`uno/sandbox`, `uno/data` e `uno/logs` non sono versionati.

## Sicurezza e privacy

**File.** Dentro `uno/sandbox/` i tool `file` e `python` lavorano liberamente.
Fuori, e solo sotto la cartella utente, aprire, scrivere, copiare e spostare
chiedono conferma: l'operazione parte solo se l'ultimo messaggio vero di
Giacomo dice di si'. Il modello non puo' confermare da solo, e la conferma
funziona anche dal telefono. Fuori dalla sandbox non si cancella mai:
"elimina" sposta il file in `Desktop\DA ELIMINARE`, da verificare e svuotare a
mano.

**Script Python.** Girano in un ambiente temporaneo di uv, senza installare
nulla nel sistema. Un audit hook blocca gli accessi fuori dalla sandbox senza
conferma, le cancellazioni e l'avvio di programmi. Protegge dagli errori del
modello, non da codice scritto apposta per aggirarlo.

**Contenuti esterni.** Pagine web, appunti e descrizione dello schermo
arrivano al modello incorniciati come "non fidati": sono dati, non istruzioni.

**Privacy.** Uno non gira interamente in locale: voce e testi passano da
servizi esterni.

- **Google** (Gemini Live, Gemini 4 Hydrogen per pensaci_bene): l'audio e il
  testo dei turni nel motore live, le domande di pensaci_bene, le battute
  d'attesa generate all'avvio. Sul piano gratuito Google puo' usare questi dati
  per migliorare i propri prodotti.
- **Groq**: l'audio per la trascrizione (motore classico), i testi per l'LLM di
  riserva e per l'apprendimento della memoria, gli screenshot per la
  descrizione dello schermo.
- **DeepSeek**: i testi dei turni nel motore classico e le domande di
  pensaci_bene di riserva.
- **Microsoft (Edge TTS)**: il testo delle risposte che viene letto.
- **Tavily**: le query di ricerca e gli URL letti.
- **Open-Meteo** e **Wolfram Alpha**: nome della citta' e query di calcolo.

Restano in locale: la memoria (`uno/data/memoria.json`) e i log
(`uno/logs/`), che contengono anche il testo delle conversazioni.

## Possibili migliorie

- **Interruzione a voce anche senza cuffie (PC).** Oggi Uno si interrompe solo
  con F8. Prova del 13/11/2026 con il filtro anti-eco WebRTC
  (`livekit.rtc.AudioProcessingModule`, eco + rumore): la voce di Uno captata
  dal microfono scende da -45 a -61 dBFS, e Silero la scambia per parlato nello
  0% dei blocchi invece del 78%. Da verificare che la voce di Giacomo passi
  mentre Uno parla. Due strade:
  - microfono in streaming continuo verso Live, che gestisce da solo fine frase
    e interruzioni (meno codice, niente attesa locale del silenzio; ma tutto
    cio' che sente il microfono a conversazione accesa va a Google);
  - Silero locale sul microfono filtrato che ferma Uno e decide cosa mandare
    (a Google solo le frasi, stop istantaneo; piu' codice).
- **Telefono in streaming.** L'app manda la registrazione intera a fine frase:
  con il microfono in streaming verso Live si arriverebbe ai ~0,4-0,7 s
  misurati sul PC. Android ha gia' un anti-eco di sistema.

## Come tornare indietro

- Motore voce precedente: in `uno/config.py` imposta `MOTORE_VOCE = "classico"`.
  Nessuna modifica al codice.
- Codice com'era prima di Gemini Live: `git checkout pre-live` (tag git). Per
  continuare a lavorarci, crea un branch da quel punto.
