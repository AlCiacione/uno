# UNO

Assistente vocale personale per Windows, in italiano. Attivazione a hotkey
(`Ctrl+Alt+Spazio` o `F8`), ascolto con rilevamento del parlato (VAD locale),
trascrizione e risposta via LLM in streaming, sintesi vocale neurale con
timbro alla PDA di Subnautica. Raggiungibile anche da telefono e tablet.

## Avvio

```bash
uv sync
uv run uno-2-0
```

Richiede un file `.env` nella root con almeno `GROQ_API_KEY` (LLM, Whisper).
Opzionali: `DEEPSEEK_API_KEY` (coding pesante), `TAVILY_API_KEY` (ricerca
web), `WOLFRAM_APP_ID` (calcolo simbolico).

## Come funziona

```
hotkey / VAD → microfono → Whisper (Groq) → LLM in streaming (Groq/DeepSeek)
  → tool calling → chunking del testo → Edge TTS + effetto PDA → altoparlanti
```

- **`uno/main.py`** — ciclo di interazione: ascolto, trascrizione, risposta,
  barge-in (interrompere Uno mentre parla).
- **`uno/llm/`** — client LLM (routing Groq/DeepSeek, streaming, tool
  calling), gestione della history e apprendimento della memoria: a
  conversazione ferma un modello rilegge i turni e salva cio' che vale la
  pena ricordare (preferenze di stile, progetti, abitudini).
- **`uno/audio/`** — VAD (Silero su ONNX Runtime), trascrizione (Whisper via
  Groq), sintesi vocale (Edge TTS + comb/EQ stile PDA, voce di riserva SAPI
  offline), earcon di interfaccia.
- **`uno/server.py`** — la stessa pipeline via HTTP per gli altri dispositivi
  (`POST /chiedi`, audio o testo in ingresso, frasi + audio in NDJSON in
  uscita), protetta da token (`UNO_SERVER_TOKEN` in `.env`). Da fuori casa
  si raggiunge via Tailscale.
- **`android/`** — app Android con widget 1x1: un tocco ascolta, un altro
  interrompe. Stesso cervello e stessa memoria del PC.
- **`uno/tools/`** — gli strumenti che l'LLM può chiamare: meteo, ricerca
  web, calcolo, Wolfram Alpha, app locali, file in sandbox, terminale
  PowerShell in sandbox, promemoria, controllo PC, memoria a lungo termine.
- **`uno/text_processing.py`** — ripulisce il testo dell'LLM per il TTS
  (numeri in parole, unità di misura, LaTeX) e decide dove tagliare lo
  stream in frasi.
- **`uno/ui/`** — pallino di stato (Tkinter): colore e pulsazione riflettono
  cosa sta facendo Uno.
- **`uno/config.py`** — tutte le costanti regolabili (soglie audio, prompt
  di sistema, whitelist della sandbox, ecc.).

## App Android

Richiede JDK 21 e Android SDK (piattaforma 36). Indirizzo del PC e token
predefiniti vanno in `android/uno.properties` (non versionato):

```
uno.url=http://<nome-pc>.<tailnet>.ts.net:8765
uno.token=<UNO_SERVER_TOKEN>
```

```bash
cd android && ./gradlew assembleDebug   # -> app/build/outputs/apk/debug/app-debug.apk
```

Sul telefono: Tailscale attivo, installa l'APK, poi widget UNO sulla home.

## Test

Nessun framework: ogni modulo critico ha un self-check con `assert`,
eseguibile da solo.

```bash
python -m uno.test_core           # numeri, chunking, history — offline
python -m uno.tools.test_tools    # sandbox, memoria, promemoria — offline
python -m uno.llm.test_apprendimento  # memoria che impara da sola — offline
python -m uno.audio.test_tts      # coda TTS, voce di riserva — richiede rete
```

## Sicurezza

Il terminale e i file esposti come tool sono confinati in `uno/sandbox/`
(whitelist di comandi, path esterni bloccati). I contenuti che arrivano dal
web, dagli appunti o dallo schermo sono passati all'LLM incorniciati come
"non fidati": dati, non istruzioni.
