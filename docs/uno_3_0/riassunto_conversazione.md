# Riassunto Conversazione & Audit UNO 3.0

**Data:** 28/11/2026 – 02/12/2026  
**Stato:** Audit completato, piano approvato, **nessuna modifica ancora al codice Python/Android** (solo documentazione aggiunta in `docs/uno_3_0/` per poter riprendere in locale).

---

## 1. Esito del Protocollo di Audit su `AlCiacione/uno`

* **Decisione architetturale:** **riscrittura del solo core orchestratore** (`uno/main.py`, `uno/core/state.py` + nuovi `events.py`, `policy.py`, `security.py`, `orchestrator.py`), preservando ed evolvendo incrementalmente tutti i moduli foglia (`audio/`, `llm/`, `tools/`, `ui/status_ui.py`, `server.py`, `android/`). Scartata la riscrittura da zero.
* **Punti emersi dal codice attuale:**
  * `main.py` oggi è sincrono a thread e si coordina tramite `state.processing_lock`, mentre `tts.py` e `live.py` hanno due event loop `asyncio` separati interni.
  * `promemoria` (`tools.py`) chiama direttamente `tts.say()` bypassando lock e conversazione attiva.
  * `StatusUI._quit` usa `os._exit(0)`, impedendo shutdown puliti (sessione Live, browser CDP, apprendimento).
  * `status_ui.py` è già disaccoppiato via `queue.Queue` + `root.after(33, ...)`; `server.py` (stdlib) e `android/` restano retrocompatibili al 100%.
  * `live.py` importa `_esegui_tool`, `_ATTESA` e `history` direttamente da `groq_client.py` (accoppiamento da estrarre in `uno/tools/dispatcher.py` in Fase 3).
  * **3 vulnerabilità da chiudere subito (Fase 0):**
    1. `_risolvi` in `file_e_python.py` non ha blacklist su `.env`, `~/.ssh`, `%APPDATA%`, `Chrome/Edge User Data`.
    2. `python_runner.py` non blocca `socket.connect` / rete in uscita negli script sandbox.
    3. `apprendimento.py` potrebbe salvare in `memoria.json` (iniettato nel `SYSTEM_PROMPT`) contenuti provenienti da turni contaminati (`tainted=True`).

---

## 2. Decisioni Approvate dall'Utente

1. **Concorrenza UI / Core:** Tkinter resta sul **main thread**; l'unico event loop `asyncio` dell'orchestratore gira su un thread dedicato (`uno-core`).
2. **Ordine di lavoro:** aggiunta una **Fase 0** preliminare per i fix rapidi di sicurezza (blacklist percorsi in `_risolvi` e `python_runner.py`, blocco `socket.connect`, protezione `apprendimento.py` dai turni tainted, pulizia `open_app`/`_processo_attivo`/clipboard Win32, redactor log), seguita da **Fase 1 → Fase 2 → Fase 3 → Fase 4**.
3. **Wake-word (Fase 2):** partire con un modello ONNX già pronto (*"Hey Jarvis"*) per validare WebRTC AEC + barge-in; sostituirlo dopo col modello custom italiano (*"Ehi Uno"*). All'attivazione del wake-word parte subito il **pre-warm di Gemini Live** mentre l'utente sta ancora parlando.
4. **Whitelist notifiche & cartelle (Fase 1):** configurabili in `uno/config.py` con default sicuri (`[]`) ed esempi pronti (WhatsApp, Telegram, Mail, Discord; `Download`).
5. **Gatekeeper `NO_OP` (Fase 1):** spento di default dietro flag in `config.py`, con cap giornaliero (10–15/giorno) già predisposto; in Fase 1 si parte con soli trigger deterministici.
6. **Voce proattiva e conferme WYHIWR:**
   * **Annunci proattivi:** Edge TTS + effetto PDA (costo 0, senza aprire Gemini Live).
   * **Conferme WYHIWR (Fase 3):** mini-popup visivo gestito da `status_ui.py` + lettura letterale del comando direttamente da Python via TTS (niente parafrasi LLM).
7. **Test AEC del 13/11:** si riparte puliti su `livekit.rtc.AudioProcessingModule` con script dedicato di calibrazione (`calibra_aec.py`), salvo recupero dello snippet originale.

---

## 3. Note su Gemini 3.8 Live (da applicare in Fase 3)

Dalla documentazione di `gemini-3.8-live` (tenendo conto che UNO usa Developer API `v1beta` e non Vertex/Enterprise):
* **Non serve ora** (Live Avatar e video 1 FPS non sono in scope).
* **Utile in Fase 3 (`uno/llm/live.py`):**
  1. Risposte tool strutturate (`{"status": ..., "retryable": False, "result": ...}`) per evitare retry in loop su blocchi WYHIWR/Tier 2.
  2. Tool call asincrone non-bloccanti per il Worker asincrono sfruttando la *polite interruption*.
  3. `custom_vocabulary` in `input_audio_transcription` (se supportato su `v1beta`) per nomi propri e termini tecnici (*Ciacio, Uno, Fluent, Tailscale, uv*).

---

## 4. Prossimo Passo per Continuare in Locale

Partire con la **Fase 0** descritta in [`piano_tecnico_modulare.md`](piano_tecnico_modulare.md), preferibilmente su un branch dedicato (es. `uno-3.0`), verificando alla fine tutti i test offline (`test_core`, `test_tools`, `test_file_e_python`, `test_groq_client`, `test_apprendimento`, `test_live`, `test_security`).
