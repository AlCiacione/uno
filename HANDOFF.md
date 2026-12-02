# HANDOFF — UNO 3.0

## Overview & How It Works
UNO è un assistente vocale personale per Windows 11 (Python 3.12 + `uv`) con doppio motore vocale (Gemini Live e pipeline classica Silero VAD / Whisper / DeepSeek / Groq / Edge TTS + DSP PDA), interfaccia a pallino Tkinter su main thread, server HTTP/NDJSON per client Android su Tailscale e tool locali sandboxati.

Il piano di evoluzione **UNO 3.0** (`docs/uno_3_0/piano_tecnico_modulare.md`) prevede una riscrittura incrementale del solo core orchestratore (`main.py`, `core/state.py` + `events.py`, `policy.py`, `security.py`, `orchestrator.py`), mantenendo ed evolvendo per fasi i moduli foglia.

## Goal
Portare a termine l'evoluzione incrementale di UNO 3.0 su branch `uno-3.0`:
- **Fase 0** (completata): hardening sicurezza immediato e pulizia tool legacy senza modificare il loop principale.
- **Fase 1** (prossima): core `asyncio` su thread dedicato (`uno-core`), `EventBus`, `Orchestrator`, Live on-demand, shutdown pulito, `context_watcher`, `notifications`, `file_watcher`, `Policy Engine` (DND + cooldown + Gatekeeper `NO_OP` spento di default) e annunci proattivi Edge+PDA.
- **Fasi 2–4**: WebRTC AEC + wake-word ONNX + barge-in (Fase 2); dispatcher unico + WYHIWR + shell 3-Tier + `reader.py` + worker asincrono (Fase 3); UI Automation COM e browser CDP isolato (Fase 4).

## Current Progress
- Branch attivo: `uno-3.0` (creato dal commit `5b898ed` con le note operative in `docs/uno_3_0/piano_tecnico_modulare.md`).
- **Fase 0 completata e verificata:**
  - `pyproject.toml` / `uv.lock`: aggiunto `psutil` (`psutil==7.2.2`).
  - `uno/core/security.py`: implementati `is_path_blacklisted`, `assert_path_allowed` (risoluzione symlink + normalizzazione case su `.env`, `.env.*`, `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.azure`, `%APPDATA%`, profili Chrome/Edge/Brave, Credentials/Vault/Notifications, `.pem/.key/.pfx/.p12`, `id_rsa*`/`id_ed25519*`) e `redact_text`.
  - `uno/tools/file_e_python.py`: integrato `assert_path_allowed` in `_risolvi`, filtrati i percorsi protetti in `_elenca` e `_cerca`, impostato `state.turno_tainted = True` su `leggi`, passato `UNO_ALLOW_NET=0` a `python_runner.py`.
  - `uno/tools/python_runner.py`: modulo stdlib-only aggiornato con `_in_blacklist` prima di `SANDBOX`/`CONSENTITI`/`LETTURA_LIBERA`, blocco rete in uscita (`socket.connect`, `socket.bind`, `socket.getaddrinfo`, `urllib.Request`) quando `UNO_ALLOW_NET=0`, e controllo `ctypes.dlopen`.
  - `uno/core/state.py`, `uno/tools/tools.py`, `uno/llm/groq_client.py`, `uno/llm/live.py`, `uno/llm/apprendimento.py`: aggiunto `state.turno_tainted` (impostato in `_frame_untrusted` e in `file(leggi)`, resettato a inizio turno), i turni tainted vengono ignorati da `apprendimento.registra_turno`.
  - `uno/tools/tools.py`: rimosso `cmd /c start` da `open_app` (ora `subprocess.Popen` con `shutil.which` + blocco estensioni script e fallback `os.startfile`), sostituito `tasklist` con `psutil.process_iter` in `_processo_attivo`, letta la clipboard in `_appunti` tramite Win32 `ctypes` senza dipendere da Tkinter (`uno/tools/test_tools.py` aggiornato di conseguenza).
  - `uno/logging_setup.py`: aggiunto `_RedactingFormatter` su tutti gli handler per oscurare chiavi API, token Bearer e percorsi sensibili.
  - `uno/core/test_security.py`: nuova suite offline di verifica sicurezza.
- Tutti i test offline eseguiti e verdi (`ok`, exit code 0): `uno.test_core`, `uno.tools.test_tools`, `uno.tools.test_file_e_python`, `uno.llm.test_groq_client`, `uno.llm.test_apprendimento`, `uno.llm.test_live`, `uno.core.test_security`.

## What Worked
- Tenere `python_runner.py` 100% stdlib-only (non importa `uno.core.security` perché gira con `uv run --no-project ... python -I`).
- Usare `os.path.normcase` + `Path.resolve(strict=False)` + `os.path.realpath` in `security.py` e `python_runner.py`.

## What Didn't Work
- Bloccare incondizionatamente `%APPDATA%` prima di `LETTURA_LIBERA` in `python_runner.py` ha rotto gli import Python (`ModuleNotFoundError: No module named 'collections.abc'`) perché `uv` installa Python in `%APPDATA%\uv\python\...`. Risolto consentendo la sola lettura dentro `LETTURA_LIBERA` purché il path non contenga componenti sensibili (`.env`, `.pem/.key`, `id_rsa*`, ecc.).

## Next Steps
1. Committare le modifiche della Fase 0 sul branch `uno-3.0` (se desiderato dall'utente).
2. Passare alla **Fase 1** di `docs/uno_3_0/piano_tecnico_modulare.md`:
   - `uno/core/events.py` (`Priority`, `Event`, `EventBus`) e aggiornamento `uno/core/state.py` (`PCState`, `TurnContext`, `AgentPhase`).
   - `uno/core/orchestrator.py` + riscrittura di `uno/main.py` (thread `uno-core` con `asyncio`, Live on-demand, bridge `server.py`, `promemoria` su bus, annunci Edge+PDA, shutdown pulito senza `os._exit(0)`).
   - `uno/daemon/context_watcher.py`, `uno/daemon/notifications.py`, `uno/daemon/file_watcher.py` e `uno/core/policy.py`.
