# HANDOFF — UNO 3.0

## Stato del progetto (07/12/2026)
- **Branch attivo:** `pulizia-over-engineering` (ultimo commit di codice: `9e881e3`).
- **Piano operativo:** [docs/piano_fasi_a_h.md](docs/piano_fasi_a_h.md).
- **Checklist prove dal vivo e criteri di via libera:** [docs/checklist_pre_uso.md](docs/checklist_pre_uso.md).
- **Manifesto e North Star:** [docs/manifesto_e_north_star.md](docs/manifesto_e_north_star.md).

## Come funziona oggi
UNO è un assistente vocale residente per Windows 11 (Python 3.12 + `uv`) basato su **due modelli**:
- **Gemini 4 Live** (`gemini-4-live`, `LIVE_THINKING = "minimal"`, `LIVE_TEMPERATURE = 0.7`, voce `Aoede`): audio bidirezionale on-demand e tool calling.
- **DeepSeek V4.1 Flash** (`deepseek-flash`): ragionamento (`pensaci_bene`, con fallback `gemini-4-hydrogen`), vision schermo (`pc("schermo")`), lettore isolato Dual-LLM (`uno/llm/reader.py`) e apprendimento memoria (`uno/llm/apprendimento.py`).
- **Edge TTS + DSP PDA** (`it-IT-IsabellaNeural`, ripiego offline SAPI): annunci proattivi e conferme WYHIWR a 0 token.
- **Architettura:** core `asyncio` su thread dedicato (`uno-core`, `EventBus` + `Orchestrator` + `PolicyEngine`), audio streaming 10 ms con WebRTC AEC (`livekit`), Silero VAD, wake-word locale `"Ehi Uno"` (ONNX) e barge-in post-AEC. Interfaccia Win32 a **bordo luminoso + isola** (`uno/ui/overlay_win32.py`, `disegno.py`, `vista.py`), icona nella tray (`uno/ui/tray.py`) e popup di conferma WYHIWR (`uno/ui/status_ui.py`).

## Completato
- **Fasi 0–4 (core UNO 3.0):** hardening sicurezza e taint tracking, orchestratore `asyncio`, AEC/VAD/barge-in, WYHIWR, shell 3-Tier (`uno/tools/shell.py`), Dual-LLM `reader.py`, worker in background (`uno/agent/worker.py`), UI Automation COM (`uno/tools/ui_control.py`), browser isolato CDP (`uno/tools/browser_cdp.py`), pulizia anti over-engineering (`85e7cb4`, `16719f7`).
- **Fase A (`c7ced2f`, `8118a0d`, `618e7be`):** sicurezza/log/framing nonce, orchestratore non bloccante, promemoria persistenti (`alle`, `ogni_giorno`, `rimanda`).
- **Fase B0 (`9547d27`):** `uno/metriche.py` (`metriche.jsonl`), costi reali e tetti giornalieri (`uno/costi.py`), errori spiegati a voce (`classifica_errore`), fix AEC.
- **Fase B (`248b162`, `fedd0fa`):** wake-word `"Ehi Uno"` (`uno/audio/models/ehi_uno.onnx`, notebook Colab in `training_wakeword/`), hotplug audio, `mic_off` (`Ctrl+Alt+M`), finezze conversazione.
- **Fase C (`fbd0f98`):** `PCState` arricchito, contesto PC inviato a Live solo al cambio (senza titoli browser), eventi di transizione, processi lunghi, blocco screenshot su app/titoli privati.
- **UI & Prompt (`6ecd1c6`, `9fb0a2b`):** nuovo system prompt conversazionale e indicatore a bordo luminoso + isola + tray (sostituisce il vecchio pallino Tkinter).
- **Fase D (`7bb9ee0`):** annunci proattivi con finestra risposta 8s a 0 token, notifiche chat raggruppate (`WhatsApp`, `Telegram`, `Discord`), watcher Download, DND manuale/orario/riepiloghi, avvisi rete e batteria.
- **Fase E (`ad8ddb6`):** memoria appresa anche post-ricerca, aggiornamento memoria in sessione con backup, autostart (`uno-autostart` / `uno_avvio.pyw`), arresto d'emergenza (`Ctrl+Alt+Esc` + `ferma_uno.bat`), riavvio e watchdog 30s.
- **Fase F (codice completato, in attesa di prove dal vivo F1):**
  - `F2`: fix app UWP/moderne (`EnumChildWindows` + fallback `EnumWindows` con gate `UI_WRITE_ALLOWLIST`, `SetFocus()` UIA, ruolo `Document` per Blocco note Win11) in `uno/win32.py` e `uno/tools/ui_control.py`.
  - `F3`: hardening browser isolato (campi sensibili `cc-number`/`cc-csc`/`one-time-code`/`iban`/`cvv`/`otp`/`pin`, controllo outbound con `memoria_fatti()` e `outbound_testi`, mini forward proxy HTTP/CONNECT locale `_LocalSafeProxy` anti DNS rebinding + `--proxy-bypass-list=<-loopback>` + WebRTC disabilitato) in `uno/tools/browser_cdp.py`.
  - `F5`: cancellazione reale dell'albero di processi (`termina_albero`, `bind_call`, `register_proc`, `cancel_call` su `tool_call_cancellation`) in `uno/agent/worker.py`, `uno/tools/file_e_python.py` e `uno/llm/live.py`.

## Prossimi passi (dal piano `docs/piano_fasi_a_h.md`)
1. **Fase F1 (Prove guidate dal vivo con l'utente):**
   - `APP1`–`APP8` (Blocco note Win11, Calcolatrice, Word/Excel/Paint, blacklist, TOCTOU) e `G1`–`G9` (`netstat -ano | findstr LISTENING`, profilo vuoto, 5 siti, indirizzi vietati), annotando gli esiti in `docs/rapporto_test.md`.
2. **Fase G residua (Robustezza):**
   - `G3`: autodiagnosi 0-token all'avvio (`diagnosi()`).
   - `G4`: comando `uno-cancella-dati`, scadenza log ruotati >30 giorni, avviso OneDrive.
   - `G5`: limiti con drop-oldest su `audio_queue`, `chunk_q` (e opzionale `ui_control._q`).
3. **Fase H residua (Rifinitura):**
   - Rinomina pacchetto/script `uno-2-0` → `uno-3-0` in `pyproject.toml` e mutex `Local\UNO_3.0`.
   - Pulizia docstring residue (`live.py`, `file_e_python.py`), spunta voci chiuse in `docs/checklist_pre_uso.md`, `graphify update .`.

## Debiti tecnici aperti sul percorso Live
*(Chiusi rispetto al 03/12: timeout primo audio/pensa, lock `chiudi_se_inattivo`, taint persistente per sessione, memoria aggiornata in sessione, testi superati in `README.md`.)*
1. **Risposte dei tool in blocco (`live.py:_rispondi`):** un tool veloce aspetta quello lento per evitare risposte doppie su `gemini-4-live`.
2. **`LIVE_THINKING = "minimal"`:** con `low` o superiore il server non emetteva le tool call (al 03/12); da riprovare con futuri aggiornamenti del modello.
3. **Annullare un tool non ferma il thread/processo sottostante:** chiuso per `shell` e `python` in **Fase F5** (`worker.cancel_call` su `tool_call_cancellation`); restano solo i tool brevi in-process senza sottoprocesso.
4. **Riconnessione in streaming:** se la sessione cade a metà turno l'utente deve ripetere.
5. **Battute d'attesa in cache (`uno/data/attese_live`):** salvate per voce e frase, non per modello.

## Comandi utili
```powershell
uv run uno-2-0                                    # avvia UNO
uv run uno-autostart                              # gestisce avvio automatico con Windows
uv run python -m uno.metriche                     # riepilogo metriche e consumi
uv run python -m uno.audio.calibra_aec            # calibrazione ritardo AEC
uv run pytest -m "not network and not slow" -q    # suite offline veloce
uv run pytest -m slow -q                          # test subprocess uv/matplotlib
uv run pytest -m network -q                       # test Edge TTS / SAPI
```
