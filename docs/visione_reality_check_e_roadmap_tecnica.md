# UNO 3.0 — Visione, Reality Check e Roadmap Tecnica

> **Istruzione per l'agente:** Leggi questo documento dall'inizio alla fine prima di proporre o scrivere codice. La **Parte 1** definisce la direzione (*North Star*) e **non è in scope**. Prima di qualsiasi modifica, esegui obbligatoriamente il **Protocollo di Audit** sulla repository esistente (`AlCiacione/uno`) e presenta all'utente una proposta argomentata (refactor vs riscrittura parziale del core).

---

## Parte 1 — Obiettivo Ideale (*North Star — NON IN SCOPE*)

L'obiettivo ideale non è un "assistente vocale attivato da scorciatoia", ma **dare una voce e una presenza continua al computer stesso**: un'entità residente nel sistema operativo che percepisce cosa accade, conversa senza frizioni fisiche e interviene in modo utile — sia su richiesta, sia di propria iniziativa.

### Come funzionerebbe il sistema ideale
* **Presenza vocale trasparente:** nessun tasto da premere. Il PC distingue sempre la voce dell'utente dai rumori di fondo e dal proprio audio in uscita. È possibile parlargli come a una persona nella stanza e interromperlo a metà frase senza cuffie.
* **Consapevolezza continua del contesto:** il sistema comprende in tempo reale cosa c'è a schermo, quali applicazioni sono aperte, quali processi stanno girando, quali notifiche arrivano e lo stato dell'utente (concentrato, in pausa, in chiamata, in gioco).
* **Proattività intelligente:** non aspetta sempre un comando. Avvisa quando un'operazione lunga termina o fallisce, filtra notifiche importanti, segnala anomalie di sistema e fa interventi contestuali asciutti e coerenti con la sua personalità, senza mai diventare invasivo.
* **Azione nativa sul sistema:** usa terminale, file, applicazioni desktop e browser come un operatore esperto, eseguendo sequenze multi-step in background mentre l'utente fa altro e riportando esiti o bivi decisionali a voce.
* **Come andrebbe costruito idealmente:** un modello multimodale (audio + visione + testo) always-on eseguito interamente in locale con latenza < 300 ms, collegato a un bus semantico nativo del sistema operativo e a una sandbox kernel-level per ogni azione.

> **Confine per l'agente:** Questa sezione serve solo a chiarire la direzione architetturale. **Non** predisporre astrazioni per funzionalità irrealistiche (es. streaming video 24/7 verso API cloud o modelli locali da 70B).

---

## Parte 2 — Reality Check: Cosa si può fare davvero oggi

Su Windows 10/11 con hardware consumer, Python 3.12 (`uv`) e API cloud (Gemini Live, DeepSeek, Groq, Tavily), tenere aperto uno stream audio/video continuo verso un LLM è insostenibile per costi, rate-limit e privacy.

Tuttavia, **l'85% dell'esperienza "Jarvis" è raggiungibile oggi** applicando un principio architetturale rigido: **osservare deve costare 0 token; pensare e parlare costano token solo quando un filtro locale decide che ne vale la pena.**

### I 4 pilastri realistici

1. **Percezione locale a costo zero (Daemon):** un servizio leggero in Python mantiene in RAM un dizionario strutturato (`pc_state`) leggendo API native di Windows (finestra attiva, stato fullscreen, microfono in uso, processi/risorse, notifiche di sistema, cartelle osservate). Nessuno screenshot continuo, nessuna chiamata LLM a riposo.
2. **Proattività controllata (Policy + Gatekeeper `NO_OP`):**
   * Gli eventi oggettivi (download/processo finito, crash/errore, promemoria, notifica prioritaria) passano da regole deterministiche.
   * Per rendere il PC più "vivo" senza prosciugare i token, un gatekeeper opzionale invia solo uno snapshot testuale compatto di `pc_state` (~150–250 token) al modello più economico disponibile (DeepSeek/Groq) con istruzione rigida: rispondi `NO_OP` nella quasi totalità dei casi; genera una frase solo se esiste un motivo concreto.
   * Un modulo *Non Disturbare* (app fullscreen, microfono occupato da altre app, cooldown duro di 30–60 minuti) blocca ogni interruzione fuori luogo e accoda gli eventi per quando l'utente torna libero.
3. **Voce continua senza hotkey obbligatoria:** wake-word locale su `onnxruntime` (già usato per Silero VAD) a valle del filtro anti-eco WebRTC (`livekit.rtc.AudioProcessingModule`). L'audio esce verso il cloud **solo** dopo il rilevamento della parola chiave; `F8` / `Ctrl+Alt+Spazio` restano attivi come fallback istantaneo.
4. **Mani chirurgiche e difese deterministiche fuori dall'LLM:**
   * **Terminale:** esecuzione diretta di binari consentiti tramite `subprocess(..., shell=False)` senza shell libera, classificata in 3 livelli di rischio con conferma vocale legata all'hash del comando esatto. Le ispezioni di sistema (processi, rete, disco) vanno fatte via librerie Python (`psutil`, `socket`, `pathlib`) invece di invocare PowerShell.
   * **App e Browser:** ricerche web recenti via Tavily; interazione fisica sul browser **solo su richiesta esplicita** e **solo su un'istanza Chrome/Edge dedicata via Chrome DevTools Protocol (CDP)** con `--user-data-dir` separato e binding su `127.0.0.1` (mai sul profilo personale con password e sessioni). Per le app desktop native, **Windows UI Automation** invece di loop di screenshot.
   * **Anti-Prompt Injection nel codice Python:** Taint Tracking + Dual-LLM lettore privo di tool (`tools=[]`) + protezione contro esfiltrazione su tool di rete. Non ci si affida mai al solo prompt di sistema.

---

## Protocollo di Audit (Obbligatorio PRIMA della Roadmap)

Prima di scrivere codice o decidere se fare refactor su `uno/` o ricominciare da capo, l'agente deve ispezionare la repository `AlCiacione/uno` e produrre un breve report su questi punti:

1. **Accoppiamento di `uno/main.py`:** verificare quanto il ciclo vocale, gli hotkey, il pallino Tkinter (`ui/status_ui.py`) e il server HTTP (`server.py`) siano legati a thread sincroni bloccanti rispetto a un'architettura `asyncio` guidata da eventi.
2. **Salute e isolamento dei moduli esistenti:** verificare cosa è già ben incapsulato e riutilizzabile:
   * `uno/llm/live.py`, `uno/llm/groq_client.py`, `uno/llm/pensa.py` (motori voce e fallback).
   * `uno/llm/apprendimento.py` e `uno/data/memoria.json` (memoria persistente).
   * `uno/audio/vad.py`, `uno/audio/tts.py`, `uno/audio/whisper.py` (pipeline audio + DSP).
   * `uno/tools/file_e_python.py` e `uno/tools/python_runner.py` (sandbox, audit hook e conferme).
   * `uno/server.py` e `android/` (integrazione mobile via Tailscale).
3. **Regola decisionale (Refactor vs Rewrite):**
   * **Refactor incrementale** se `llm/`, `audio/`, `tools/` e `server.py` sono già disaccoppiati da `main.py` (si sostituisce solo il loop principale con l'Event Bus).
   * **Riscrittura del solo core orchestratore** (`main.py`, `core/state.py`), mantenendo intatti i moduli foglia elencati sopra, se la gestione attuale dei thread rende instabile la convivenza tra eventi asincroni, audio streaming e UI.
   * **Scarta la riscrittura totale da zero** salvo impedimenti strutturali dimostrati nel codice: audio, memoria, conferme e client Android incorporano già soluzioni a edge-case reali e non vanno persi.

---

## Parte 3 — Roadmap Tecnica, Architettura e Sicurezza

### Architettura target (3 Livelli)

* **Livello 1 — Sensori & Input (100% locale):** WebRTC AEC + Wake-word ONNX + Silero VAD, fallback Hotkey, Watcher di contesto Windows (`win32gui`, `psutil`, notifiche), endpoint HTTP mobile (`server.py`).
* **Livello 2 — Orchestratore & Policy (`uno/core/`):** Event Bus asincrono (`asyncio.PriorityQueue`), gestore di stato (`pc_state`, `turn_context`), Policy di disturbo (DND + cooldown + priorità), Gatekeeper `NO_OP`, Taint Tracker e Registro Conferme (WYHIWR).
* **Livello 3 — Cervello & Action Layer (`uno/llm/`, `uno/agent/`, `uno/tools/`):**
  * **Canale Vocale (bassa latenza):** Gemini Live / Motore Classico (risponde subito, non resta bloccato da operazioni lunghe).
  * **Worker Asincrono:** esegue comandi shell o azioni UI/browser (> 2s) in background e pubblica il risultato sull'Event Bus a fine task o in caso di errore/bivio.
  * **Lettore Isolato (Dual-LLM):** chiamata con `tools=[]` dedicata a riassumere input esterni non fidati (pagine web, notifiche, appunti, screenshot) prima che raggiungano il modello principale.

### Bozza struttura della repository (evoluzione di `uno/`)

```text
uno/
  main.py                  # Bootstrap asyncio, wiring dei moduli, shutdown pulito
  config.py                # Costanti, policy proattività, whitelist/blacklist tool e shell
  core/
    events.py              # Event Bus (Event dataclass, priorità, asyncio.PriorityQueue)
    state.py               # pc_state, stato conversazione, TaintState, PendingAction
    policy.py              # Regole DND (fullscreen, mic in uso), cooldown, gatekeeper NO_OP
    security.py            # Classificatore shell 3-Tier, hash conferma WYHIWR, redactor log
  daemon/
    context_watcher.py     # Finestra attiva, fullscreen, mic in uso (WASAPI), CPU/RAM/processi
    notifications.py       # Listener notifiche Windows con filtro whitelist + fallback sicuro
    file_watcher.py        # Opzionale: eventi su cartelle osservate (es. Download)
  audio/
    aec.py                 # Wrapper WebRTC APM (frame 10 ms a 16 kHz mono + stream delay)
    wakeword.py            # Inferenza wake-word locale via onnxruntime
    vad.py                 # Silero VAD (esistente, alimentato da audio post-AEC)
    whisper.py             # Esistente
    tts.py                 # Esistente
    earcon.py              # Esistente
  llm/
    live.py                # Esistente (esteso per iniettare eventi proattivi dal bus)
    groq_client.py         # Esistente
    reader.py              # Dual-LLM senza tool (tools=[]) per dati esterni non fidati
    pensa.py               # Esistente
    history.py             # Esistente
    apprendimento.py       # Esistente
  agent/
    worker.py              # Esecutore asincrono in background per task lunghi/multi-step
  tools/
    tools.py               # Esistente (meteo, ricerca, calcolo, promemoria, pc, memoria)
    file_e_python.py       # Esistente (integrato con TaintState e blacklist percorsi)
    shell.py               # Esecuzione controllata 3-Tier (binari diretti, shell=False)
    ui_control.py          # Windows UI Automation (worker COM dedicato)
    browser_cdp.py         # Controllo browser su richiesta via CDP (profilo isolato)
  ui/
    status_ui.py           # Pallino di stato Tkinter (thread isolato + coda thread-safe)
  server.py                # Esistente (collegato all'Event Bus)
```

---

### Roadmap in 4 Fasi Incrementali

#### Fase 1 — Sistema Nervoso: Event Bus, Context Watcher e Proattività Base
* **Obiettivo:** trasformare UNO da assistente reattivo a daemon event-driven consapevole dello stato del PC, con costo 0 a riposo.
* **Deliverable:**
  * `uno/core/events.py` e refactor di `main.py` su loop `asyncio` (mantenendo `status_ui.py` su thread dedicato tramite `queue.Queue` + `root.after`).
  * `uno/daemon/context_watcher.py`: aggiorna `pc_state` ogni 1–2s (finestra attiva, fullscreen, microfono in uso da altri processi, monitoraggio processi lunghi).
  * `uno/daemon/notifications.py`: lettura notifiche Windows filtrata per whitelist di app, con degradazione pulita se i permessi di sistema non sono disponibili.
  * `uno/core/policy.py`: blocco DND, coda silenziosa degli eventi differiti, cooldown globale e gatekeeper `NO_OP` opzionale con tetto giornaliero.
* **Non-Goals:** nessuna modifica a wake-word, nessun nuovo tool di shell/browser/UI.
* **Criteri di verifica:**
  * Self-check offline (`assert`) su priorità Event Bus, blocco DND (fullscreen / mic occupato), rispetto del cooldown e rilascio eventi differiti.
  * Test reale: UNO tace durante un'app fullscreen e annuncia l'evento appena si torna sul desktop. Consumo token a riposo = 0.

#### Fase 2 — Voce Continua: Wake-Word Locale + Barge-In Anti-Eco
* **Obiettivo:** rendere UNO attivabile e interrompibile a voce senza cuffie, mantenendo `F8` come fallback affidabile.
* **Deliverable:**
  * `uno/audio/aec.py`: integrazione stabile di `livekit.rtc.AudioProcessingModule` con chunk fissi da 10 ms (160 campioni a 16 kHz mono int16), passaggio sincronizzato del reverse stream (playback) e calibrazione `stream_delay_ms`.
  * `uno/audio/wakeword.py`: pipeline locale su `onnxruntime` puro (melspectrogram + embedding + classificatore).
  * Barge-in locale: Silero VAD sul segnale post-AEC interrompe immediatamente il playback di UNO quando rileva voce reale dell'utente.
* **Non-Goals:** nessuno stream continuo 24/7 verso Gemini Live; la connessione audio cloud si apre solo dopo wake-word o hotkey.
* **Criteri di verifica:**
  * Self-check offline sulla catena `aec -> wakeword -> vad`.
  * Test su altoparlanti: 0 auto-attivazioni mentre UNO parla; interruzione vocale funzionante entro < 500 ms.

#### Fase 3 — Sicurezza Deterministica, Terminale 3-Tier e Worker Asincrono
* **Obiettivo:** dare a UNO capacità operative reali sul terminale senza esporre il PC a prompt injection o comandi distruttivi, eseguendo operazioni lunghe senza congelare la voce.
* **Deliverable:**
  * `uno/core/security.py`:
    * **Taint Tracking:** `turn.tainted = True` scatta automaticamente appena il turno legge dati esterni (Tavily, notifiche, appunti, screenshot, file letti, pagine CDP). Con `tainted=True`:
      * i tool di mutazione (Tier 1, scrittura file fuori sandbox, azioni UI/browser) sono bloccati salvo conferma WYHIWR esplicita con avviso di contesto esterno;
      * i tool di rete in uscita (es. ricerche o URL arbitrari) applicano un controllo anti-esfiltrazione per impedire che contenuti di file locali o `memoria.json` vengano concatenati in query/URL.
    * **Conferme WYHIWR (*What You Hear Is What Runs*):** per ogni azione Tier 1, il codice Python (non l'LLM) genera la descrizione letterale del comando/argomenti, la lega a un hash SHA-256 con TTL 60s e la esegue solo dopo conferma esplicita dell'utente nel turno successivo.
    * **Classificatore Shell a 3 Tier (`shell=False` obbligatorio):**
      * *Tier 0 (Read-only libero):* ispezioni di sistema fatte preferibilmente in Python (`psutil`, `pathlib`) o tramite allowlist stretta di eseguibili diretti (`winget search`, `git status`, `ipconfig`, `ping`) invocati come `argv` esplicito.
      * *Tier 1 (Mutazione con conferma WYHIWR):* binari in allowlist (`winget install/upgrade`, `uv`, `git` mutativi, script locali in cartella autorizzata) sempre con `shell=False` e argomenti validati.
      * *Tier 2 (Divieto assoluto, mai eseguibile):* invocazione di interpreti shell generici (`powershell`, `pwsh`, `cmd`, `bash`, `wsl`) con flag di comando arbitrario (`-Command`, `-EncodedCommand`, `/c`), download+esecuzione, modifica registro di sistema, cancellazioni ricorsive distruttive e qualsiasi percorso che tocchi file/cartelle in blacklist.
  * `uno/llm/reader.py`: Dual-LLM (`tools=[]`) che riceve dati grezzi esterni e restituisce solo un riassunto testuale ripulito al cervello principale.
  * `uno/tools/shell.py` + `uno/agent/worker.py`: esecuzione asincrona con timeout, cattura stdout/stderr troncata e notifica sull'Event Bus a completamento.
* **Non-Goals:** nessun controllo GUI/browser in questa fase; nessuna gestione autonoma di interi repository o sessioni di coding multi-ora.
* **Criteri di verifica:**
  * Suite di self-check avversariali (`assert`): tentativi di iniezione argomenti, tentativi di invocare `powershell -enc` o `cmd /c`, path traversal verso `.env` o `~/.ssh`, blocco automatico quando `tainted=True`, scadenza hash conferma dopo 60s, impossibilità di auto-conferma da parte del modello.

#### Fase 4 — Mani su App Desktop e Browser Isolato (Solo su Richiesta)
* **Obiettivo:** permettere a UNO di interagire fisicamente con app desktop e pagine web solo quando l'utente lo chiede esplicitamente.
* **Deliverable:**
  * `uno/tools/ui_control.py`: lettura selettiva dell'albero UI e azioni mirate (focus, click, input) via Windows UI Automation su un thread worker dedicato con inizializzazione COM corretta; conferma WYHIWR per azioni irreversibili (invio, eliminazione, acquisto/conferma form).
  * `uno/tools/browser_cdp.py`: controllo tramite protocollo CDP (es. client leggero WebSocket/HTTP senza dipendenze pesanti via `pip`) di un'istanza dedicata di Chrome/Edge lanciata con `--user-data-dir=<cartella_isolata>` e `--remote-debugging-port` vincolato esclusivamente a `127.0.0.1`. Attivabile solo su richiesta esplicita dell'utente.
* **Non-Goals:** nessuna navigazione autonoma in background; nessun accesso al profilo Chrome/Edge quotidiano dell'utente.
* **Criteri di verifica:**
  * Verifica che il profilo browser CDP sia isolato (zero cookie/password/sessioni condivise con il browser principale) e raggiungibile solo da `127.0.0.1`.
  * Test end-to-end su richiesta (es. apertura pagina, lettura selettiva tramite `reader.py`, azione guidata) con verifica che `turn.tainted` si attivi correttamente.

---

### Criticità di Sicurezza e Privacy (Checklist Vincolante)

* **Prompt Injection indiretto:** notifiche Windows, risultati Tavily, pagine CDP, appunti di sistema e screenshot sono **sempre input ostili**. Devono passare da `reader.py` (`tools=[]`) e impostare `turn.tainted = True`.
* **Blacklist percorsi hard-coded:** `.env`, `~/.ssh`, `%LOCALAPPDATA%\Google\Chrome\User Data`, `%LOCALAPPDATA%\Microsoft\Edge\User Data`, `%APPDATA%`, file di credenziali Windows e chiavi private devono essere inaccessibili a `file_e_python.py`, `python_runner.py` e `shell.py` anche in sola lettura (risolvendo sempre i symlink/path reali con `Path.resolve()` prima del controllo).
* **Privacy audio e contesto:**
  * AEC, wake-word, VAD e `context_watcher.py` girano **esclusivamente in locale**.
  * Titoli di finestra e notifiche di app fuori whitelist (password manager, home banking, finestre in incognito) non devono mai lasciare il PC né essere salvati nei log.
  * I log locali (`uno/logs/`) devono passare da un redactor che maschera pattern di chiavi API, token e percorsi sensibili.
* **Tetto costi e anti-loop:** il Gatekeeper `NO_OP` e il Worker asincrono devono avere rate-limit (chiamate/minuto) e cap giornaliero configurabile in `config.py`, con degradazione silenziosa al raggiungimento del limite.

---

## Parte 4 — Trappole Tecniche Note e Decisioni Aperte

### Trappole tecniche da anticipare (Windows + Python 3.12)
1. **Wake-word in italiano su Python 3.12 (`onnxruntime`):** `openwakeword` tenta spesso di installare `tflite-runtime` (problematico su Python 3.12); forzare `onnxruntime` puro evita il problema. Inoltre, i modelli pre-addestrati di `openWakeWord` sono in inglese: per una parola chiave italiana pulita (es. *"Ehi Uno"*) andrà addestrato un piccolo modello `.onnx` custom (via pipeline sintetica Piper TTS + Colab) oppure usato temporaneamente un wake-word già pronto in fase di test.
2. **Notifiche Windows senza packaging MSIX:** `UserNotificationListener` di WinRT in uno script Python unpackaged può fallire o negare l'accesso su alcune configurazioni Windows per mancanza di identità di pacchetto. L'implementazione di `notifications.py` deve prevedere test immediato di disponibilità all'avvio e, se WinRT non è autorizzabile, valutare la lettura in sola lettura del DB locale delle notifiche Windows (`wpndatabase.db` copiato in memoria/temp per evitare lock SQLite) oppure disattivare pulitamente il solo modulo notifiche senza impattare il daemon.
3. **WebRTC AEC e latenza hardware:** `AudioProcessingModule` lavora su frame rigorosi da 10 ms (160 campioni a 16 kHz mono) e degrada drasticamente se il playback (reverse stream) e il microfono (near-end) sono fuori sincrono o hanno drift di clock. Va previsto un buffer circolare con calibrazione di `stream_delay_ms` sui dispositivi reali dell'utente.
4. **Tkinter + `asyncio` + COM (UI Automation):**
   * Tkinter (`status_ui.py`) deve restare isolato sul proprio thread grafico, ricevendo aggiornamenti solo via `queue.Queue` + `root.after(...)`.
   * Windows UI Automation usa COM: tutte le chiamate in `ui_control.py` vanno eseguite su un singolo thread worker dedicato inizializzato con `CoInitialize` / `CoUninitialize` per evitare freeze o errori randomici da thread pool `asyncio`.
5. **Chrome CDP moderno:** le versioni recenti di Chrome (136+) richiedono obbligatoriamente un `--user-data-dir` non predefinito per abilitare `--remote-debugging-port`. Questo si allinea perfettamente al requisito di isolamento della Fase 4.

### Decisioni aperte (l'agente deve chiedere conferma prima di implementare)
* **Parola chiave (wake-word):** scegliere un'espressione foneticamente distinta per evitare falsi positivi nel parlato italiano ("Uno" da solo è troppo frequente come articolo/numero; meglio *"Ehi Uno"* o un nome dedicato).
* **Whitelist notifiche e app osservate:** definire quali app possono svegliare UNO (es. client mail, calendario, messaggistica scelta) e quali vanno ignorate per default.
* **Accensione del Gatekeeper `NO_OP`:** decidere se attivarlo già in Fase 1 o partire con soli trigger deterministici e accendere i commenti contestuali solo dopo qualche giorno di calibrazione reale.

### Nota progettuale finale
Il confine tra un PC "vivo" e un PC fastidioso è sottilissimo. Farlo commentare di continuo stanca in 48 ore: la vera sensazione di intelligenza arriva quando **tace il 95% del tempo** e interviene solo quando ha un'informazione utile o una battuta secca al momento giusto — e soprattutto quando puoi delegargli azioni reali sapendo che, a livello di codice, una pagina web o una notifica non potranno mai fargli eseguire un comando nascosto.