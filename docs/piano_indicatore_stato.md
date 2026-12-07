# Piano: nuovo indicatore di stato (bordo luminoso + isola)

Sostituisce il pallino in alto a destra (`uno/ui/status_ui.py`). Decisioni prese col prototipo (7/12/2026):

| Elemento | Decisione |
|---|---|
| Bordo luminoso sopra la barra delle applicazioni | **Sì** (ascolto, pensa, parla) |
| Isola con testo in alto al centro | **Sì**, posizione in alto così com'è |
| Puntino accanto al mouse | **No**, scartato |
| Animazione "sto pensando" | Da rifinire esteticamente (fase 1) |
| Bordi | **Lisci** (antialiasing vero); Tk si può sostituire per il disegno |

Principio guida (da Alexa e Google): **lo stato si riconosce dal movimento, il colore è riservato alle eccezioni.** A riposo non si vede niente.

---

## 0. Cosa cambia, in breve

- **Disegno:** non più `tk.Canvas`. Le due sovrimpressioni diventano finestre Win32 *layered* con alpha per pixel (`UpdateLayeredWindow`), disegnate con **Pillow** (forme) e **numpy** (bagliore). Bordi e sfumature lisci, ombra morbida, testo antialiasato.
- **Tk resta** solo per il ciclo principale, i dialoghi ("Microfono…", "Comandi consentiti…") e il popup di conferma WYHIWR. Le finestre Win32 nascono nello stesso thread di Tk, quindi il ciclo di messaggi di Tk le serve già: nessun thread in più.
- **Menu:** il pallino era l'unica cosa cliccabile. Bordo e isola sono attraversabili dai clic, quindi il menu passa a un'**icona nell'area di notifica** (tray), che fa anche da indicatore fisso di muto/microfono spento.
- **Stato:** la UI non riceve più colori (`set_status("#00FF00")`). Legge la **fase** (`state.phase`, che esiste già) e un elenco di **condizioni** (microfono spento, senza rete, quota finita…) con il loro testo.
- **Privacy:** le sovrimpressioni sono **escluse dalle catture dello schermo** (`SetWindowDisplayAffinity`): non compaiono negli screenshot che UNO stesso manda a Gemini, né in condivisione schermo.

Dipendenze nuove: `Pillow` (disegno), `pystray` (tray, puro Python, si appoggia a Pillow). Niente Qt, salvo il piano B della fase 0.

---

## Fase 0 — Prova tecnica del disegno liscio (mezza giornata)

**Scopo:** confermare che la strada "finestra Win32 layered nel thread di Tk" funziona prima di costruirci sopra.

**Istruzioni.**
1. `uv add pillow pystray`.
2. Nuovo file `uno/ui/overlay_win32.py`, ~120 righe, solo ctypes:
   - DLL caricate a parte, `ctypes.WinDLL("user32", use_last_error=True)` (idem `gdi32`): non `ctypes.windll.user32`, che è condiviso con `uno/win32.py` e `pystray` e i cui `argtypes` si sovrascriverebbero a vicenda.
   - `RegisterClassW` una volta, con `DefWindowProcW` come procedura (le finestre non ricevono input). Il puntatore `WNDPROC` va tenuto in una variabile **a livello di modulo**: se il garbage collector lo libera, crash nativo al primo messaggio.
   - `CreateWindowExW` con stili estesi `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`, stile `WS_POPUP`. Così: niente bordo, niente pulsante in barra, niente furto di focus, clic che passano attraverso.
   - Classe `Overlay` con metodi:
     - `mostra(immagine_bgra_premoltiplicata, x, y)`: crea un DIB section 32 bit (`CreateDIBSection`), copia i byte, chiama `UpdateLayeredWindow(hwnd, hdc_schermo, (x, y), (w, h), hdc_mem, (0, 0), 0, BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA), ULW_ALPHA)`. Riusa il DIB se la dimensione non cambia.
       - In `BITMAPINFOHEADER`, **`biHeight = -h`** (negativo): DIB dall'alto in basso, come gli array numpy. Con `h` positivo l'immagine esce capovolta.
       - Al passaggio da nascosta a visibile: `ShowWindow(hwnd, SW_SHOWNOACTIVATE)` dopo `UpdateLayeredWindow` (che da sola aggiorna il buffer ma non mostra la finestra). Mai `SW_SHOW`, che ruba il focus.
     - `nascondi()`: `ShowWindow(SW_HIDE)` (non disegnare frame trasparenti a vuoto).
     - `in_primo_piano()`: `SetWindowPos(HWND_TOPMOST, …, SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE)`; chiamata ogni ~500 ms, non a ogni frame.
     - `escludi_da_cattura()`: `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE=0x11)`; se fallisce (Windows vecchio) logga e prosegue.
     - `chiudi()`: `DestroyWindow`, libera DIB e DC.
   - **Attenzione:** i byte devono essere BGRA **premoltiplicati** (r, g, b moltiplicati per a/255), altrimenti i bordi diventano aloni chiari.
3. DPI: in `main.py`, prima di creare `tk.Tk()`, chiamare `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)` (fallback `shcore.SetProcessDpiAwareness(2)`). Fattore di scala = `GetDpiForWindow(hwnd) / 96` (non `GetDpiForSystem()`, che non si aggiorna se cambi la scala senza uscire da Windows); tutte le misure del piano sono a 96 DPI e vanno moltiplicate.
   - Dialoghi Tk: `tk scaling` sistema i font in punti ma **non** i valori in pixel di `status_ui.py` (`wraplength=310`, `padx=10`, `pady=8`, …). Provare già qui il popup WYHIWR al 150%; se esce stretto, moltiplicare quei valori per il fattore di scala.
4. Script di prova `scripts/prova_overlay.py`: una pillola Pillow con ombra a 30 fps per 10 s.

**Criteri di riuscita (tutti):**
- bordi della pillola lisci a 100% e 150% di scala;
- i clic passano attraverso;
- resta davanti anche dopo aver cliccato sulla barra delle applicazioni;
- non compare in uno screenshot (`Win+Shift+S`);
- CPU sotto il 2% a 30 fps, memoria stabile in 10 minuti (nessuna perdita di GDI: Task Manager → colonna "Oggetti GDI" ferma).

**Piano B** se qualcosa fallisce in modo non risolvibile: le due sovrimpressioni in **PySide6** (`Qt.WindowTransparentForInput | FramelessWindowHint | WindowStaysOnTopHint | Tool`, `WA_TranslucentBackground`, `QPainter` con antialiasing) su un thread proprio con `QApplication`. Costa ~100 MB di dipendenza: solo se serve davvero.

---

## Fase 1 — Laboratorio visivo e rifinitura del "sto pensando"

**Scopo:** decidere l'aspetto definitivo con te, sullo schermo vero, *prima* di toccare UNO.

**Istruzioni.**
1. Nuovo `uno/ui/disegno.py`: **funzioni pure**, nessun Win32 e nessuno stato globale. Ricevono tempo, livello audio e scala, restituiscono un array numpy BGRA premoltiplicato.
   - `bordo(stato, t, livello, larghezza, scala) -> np.ndarray`
   - `isola(vista, t, livello, scala, font) -> np.ndarray`
   - Pure = testabili e usate identiche dal laboratorio e da UNO.
2. Nuovo `scripts/lab_indicatore.py`: il prototipo attuale riscritto sopra `disegno.py` + `overlay_win32.py`, con lo stesso pannellino (scenario automatico, bottoni di stato) e in più:
   - un selettore della variante di "pensa" (A/B/C, sotto);
   - cursori per velocità, altezza del bordo, intensità;
   - un bottone "Copia valori" che stampa i parametri scelti, da incollare in `config.py`.

**Bordo luminoso — specifica.**
- Altezza 14 px (a 96 DPI), appoggiato al bordo superiore della barra delle applicazioni (`rcWork.bottom` da `GetMonitorInfoW`). Se la barra si nasconde da sola o sta su un altro lato, e **a schermo intero** (`state.pc_state.is_fullscreen`): in fondo al monitor (`rcMonitor.bottom`). Altrimenti col video a tutto schermo resterebbe sospeso 48 px sopra il fondo.
- Sfumatura verticale con alpha esponenziale: pieno in basso, zero in alto (`alpha(y) = exp(-y / 3.5px)`), così sembra luce e non una striscia.
- Profilo orizzontale con estremità che svaniscono (ultimi 6% della larghezza): niente tagli netti agli angoli.
- **Ascolto:** azzurro `#33D1FF`, intensità `0.3 + 0.7 × volume microfono` (attacco rapido, rilascio lento come oggi).
- **Parla:** blu `#3D7BFF`, intensità che segue il volume della voce di UNO.
- **Transizioni:** dissolvenza incrociata di 180 ms tra stati, entrata 250 ms, uscita 400 ms. Mai salti netti.

**"Sto pensando" — tre varianti da provare nel laboratorio** (oggi è un blocco che va avanti e indietro: troppo meccanico).
- **A. Cometa morbida:** una luce a profilo gaussiano (larghezza ~12% dello schermo) con scia sfumata che attraversa da sinistra a destra in 1,6 s con andamento ease-in-out, pausa 0,2 s, poi riparte. Colore che scorre lungo la luce da viola `#9C7CFF` ad azzurro `#4FC3FF`. Base tenue che respira (0,2 ↔ 0,35, periodo 2,4 s).
- **B. Convergenza:** due luci partono dagli angoli e si incontrano al centro, dove si fondono in un lampo leggero; ciclo 1,8 s. Simmetrica, più "calma".
- **C. Onda:** un'ondulazione di luminosità (sinusoide lunga mezza larghezza) che scorre continua, come la "moving wave" di Alexa. La meno appariscente.
- Mia preferenza di partenza: **A**. La scelta finale è tua dopo averle viste.

**Isola — specifica.**
- Pillola alta 34 px, raggio pieno, fondo `#1C1C21` al 94%, bordo interno di 1 px `#FFFFFF` al 8% (dà profondità), ombra morbida (sfocatura gaussiana 8 px, alpha 35%, spostata 2 px in basso).
- Disegno forme a 3× e riduzione con `Image.resize(LANCZOS)`: bordi lisci. Testo disegnato **dopo** la riduzione, a 1×, con `ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 13 × scala)`: resta nitido.
- **Prestazioni:** supersampling, sfocatura e `LANCZOS` a 30 fps su una pillola grande (a 150% ~2600×250 px a 3×) sforerebbero il 2% di CPU. Quindi: **sfondo pillola + ombra in cache** per `(larghezza, colore, scala)`; a ogni frame si ricompongono solo l'icona (24×24) e il testo. Durante l'allargamento si arrotonda la larghezza a passi di 4 px per riusare la cache.
- La bitmap ha **18 px di margine trasparente** attorno alla pillola, altrimenti l'ombra sfocata viene tagliata dai bordi della finestra.
- Larghezza animata con una molla smorzata (non un'interpolazione lineare): si allarga con un leggero assestamento, si richiude senza rimbalzo. Testo che compare in dissolvenza 120 ms dopo l'allargamento.
- Larghezza massima 560 px; testo più lungo → si mostra la **coda** (le ultime parole), come i sottotitoli.
- Icona a sinistra: pallino che pulsa col volume (parla), arco con scia a gradiente che ruota in 1,1 s (pensa, stessa palette della variante scelta per il bordo), cerchio barrato (microfono spento), punto che respira (avviso, conferma).

**Fatto quando:** hai scelto la variante di "pensa", colori e misure, e i valori sono annotati in fondo a questo documento.

---

## Fase 2 — Modello di stato: fasi e condizioni al posto dei colori

**Scopo:** la UI deve sapere *cosa* succede, non *che colore* usare.

**Istruzioni.**
1. **`uno/core/state.py`:**
   - Togliere `set_status`, `poll_status`, `_ui_status_queue`.
   - Aggiungere le condizioni persistenti (thread-safe, con lock):
     ```python
     condizioni: dict[str, tuple[str, str, float]]  # codice -> (livello, testo, da_quando)
     def segnala(codice: str, testo: str, livello: str = "avviso") -> None
     def risolvi(codice: str) -> None
     def condizioni_attive() -> list[tuple[str, str, str, float]]
     ```
     Livelli: `"errore"`, `"avviso"`, `"info"`. Codici previsti: `live_rete`, `live_chiave`, `live_quota`, `live_server`, `live_altro` (uno per ogni voce di `ERRORI_LIVE`), `aec_spento`, `wakeword_ko`.
   - Aggiungere `sottotitolo: str`, `sottotitolo_ts: float` (ultimo pezzo arrivato) e `fine_parla_ts: float` (quando la fase è uscita da `SPEAKING`), più `tool_in_corso: bool` (vedi punto 4).
   - `muted`, `mic_off`, `mic_assente` **restano booleani** (li usano audio, hotkey e menu) e **non** entrano in `condizioni`. Le regole "estesa per qualche secondo, poi compatta" però hanno bisogno di sapere *da quando* sono veri: il coordinatore UI (fase 3) tiene un registro `{nome: istante in cui è diventato True}` aggiornato a ogni tick, e passa a `scegli_vista` un'unica lista di `Condizione(codice, livello, testo, da_quando)` che unisce `state.condizioni` e questi tre booleani. `muted` resta fuori dall'isola (solo tray).
   - **`tests/conftest.py`:** la fixture `autouse` che oggi svuota `state._ui_status_queue` (riga ~31) va aggiornata **nello stesso commit**, altrimenti si rompe tutta la suite: azzera invece `condizioni`, `sottotitolo`, `sottotitolo_ts`, `fine_parla_ts`, `tool_in_corso`.
2. **Sostituire le ~25 chiamate a `set_status`** (`orchestrator.py`, `live.py`, `aec.py`) e aggiungere le segnalazioni che oggi mancano:
   - `wakeword.py`: se `config.WAKEWORD_ENABLED` e il caricamento fallisce o mancano i modelli (`available = False`) → `state.segnala("wakeword_ko", "Wake-word non disponibile, usa F8")`.
   - `orchestrator._handle_mic_toggle` e simili: oggi spengono il pallino con `set_status(UI_COLOR_IDLE)`; basta cancellare la riga.

   Regola per ognuna:
   - se accanto c'è già `state.phase = …` con lo stesso significato → **cancellare** la riga (la UI legge la fase);
   - se è un errore o un avviso → `state.segnala(codice, testo)`; nel punto in cui il problema rientra (turno Live riuscito, rete tornata, microfono ritrovato) → `state.risolvi(codice)`;
   - `UI_COLOR_IDLE` dopo un errore → nulla: l'errore resta finché non viene risolto, non lo cancella il ritorno a riposo.
3. **`live.ERRORI_LIVE`:** la tupla `(frase, colore, retryable)` diventa `(frase, testo_breve, livello, retryable)`, es. `"quota": ("Ho finito la quota di Gemini per ora.", "Quota Gemini finita", "errore", False)`. Il testo dell'isola aggiunge l'ora (`· 14:32`).
4. **Fase "pensa" nei turni Live.** Oggi la fase resta `LISTENING` dalla fine del tuo parlato fino al primo audio della risposta, perché `live.avvia_stream` **si blocca** (`_avvia_gen`) finché non arriva il primo blocco audio; poi l'orchestratore mette `SPEAKING`.
   - **Inizio di "pensa":** in `_produce_audio` dell'orchestratore, appena `vad.stream_utterance_with_vad` ritorna, impostare `state.phase = THINKING` **solo se** `spoke_flag["ok"] and not state.stop_event.is_set()`. Con silenzio o interruzione la fase non cambia (ci pensa il `finally` del ciclo).
   - **Fine di "pensa":** resta il punto attuale, `state.phase = SPEAKING` dopo il ritorno di `avvia_stream`.
   - **Tool dentro il turno: non toccare `state.phase`.** `vad.py` usa `SPEAKING` per il barge-in, e mentre il tool lavora può star suonando la battuta d'attesa: cambiare fase dal thread di Live romperebbe il barge-in. Serve invece un flag solo per la UI, `state.tool_in_corso`, messo a `True` quando `_turno` avvia tool (dove oggi si riempie `pending_tools`) e a `False` dove si fa già `tools_attivi.clear()`. La vista mostra "pensa" sul bordo quando `phase == SPEAKING and tool_in_corso and tts_level ≈ 0`.
   - Prima di cambiare, controllare con `grep "AgentPhase.LISTENING"` che nessuno dipenda dalla fase `LISTENING` in quella finestra (oggi nessuno, a parte gli assegnamenti).
5. **Sottotitoli:**
   - In `live.solo_audio`, gli eventi `("testo", pezzo)` (oggi scartati) aggiornano `state.sottotitolo` e `sottotitolo_ts`. Gli eventi arrivati prima del primo audio non si perdono: `_avvia_gen` li conserva e `_riprendi` li ripassa.
   - **Quando si azzera:** al **primo `"testo"` di una nuova risposta**, non all'inizio del turno. In conversazione continua il turno successivo riparte subito, e azzerare lì farebbe sparire il sottotitolo in 0 ms.
   - **Quanto resta:** sempre visibile finché la fase è `SPEAKING`, a prescindere da `sottotitolo_ts` (su frasi lunghe l'ultimo pezzo di testo arriva ben prima della fine dell'audio). I 2 s finali si contano da `max(fine_parla_ts, sottotitolo_ts)`.
   - **Cosa non ha sottotitoli, di proposito:** le frasi dette con `tts.say` (errori, avvisi fissi, "Non trovo il microfono"). Sono già riassunte dal testo dell'isola. I turni proattivi via `live.avvia_sistema` passano da `solo_audio` e li hanno.
   - **`config.UI_ISOLA_IN_ASCOLTO`** (default `False`): mostra cosa stai dicendo leggendo **`state.testo_utente`**, che `_turno` aggiorna già in tempo reale. Non dagli eventi `"utente"` in `solo_audio`: lì arrivano solo dopo il primo audio di risposta, quando hai già finito.
6. **Funzione pura di scelta** in `uno/ui/vista.py`:
   ```python
   def scegli_vista(phase, condizioni: list[Condizione], wyhiwr_attivo: bool,
                    sottotitolo, sottotitolo_ts, fine_parla_ts, tool_in_corso,
                    is_fullscreen, ora) -> Vista
   ```
   - `wyhiwr_attivo` viene dalla UI (`self._wyhiwr_win is not None`), **non** da `phase == CONFIRMING`: in conversazione la fase torna `LISTENING` mentre il popup è ancora aperto. Così isola ambra e popup restano sincronizzati, anche allo scadere del tempo.
   `Vista` = cosa fa il bordo (spento/ascolto/pensa/parla + volume da usare) e cosa mostra l'isola (nascosta/compatta/estesa, icona, colore, testo). Tutta la logica delle regole sotto sta qui, non nel codice di disegno.

**Regole dell'isola (priorità dall'alto):**

| # | Situazione | Isola |
|---|---|---|
| 1 | Popup di conferma WYHIWR aperto (`wyhiwr_attivo`) | Ambra, "Conferma richiesta"; il popup Tk si apre **sotto** l'isola, centrato |
| 2 | Errore (`live_chiave`, `live_quota`, `mic_assente`) | Rosso, testo + ora. Estesa 5 s, poi **compatta** (solo icona) finché non si risolve |
| 3 | `mic_off` | Cerchio barrato rosso. "Microfono spento" per 3 s, poi compatta finché resta spento |
| 4 | Avviso (`live_rete`, `live_server`, `aec_spento`, `wakeword_ko`) | Arancione, estesa 5 s, poi compatta |
| 5 | UNO parla e c'è un sottotitolo | Blu, sottotitolo che si scrive; resta per tutto `SPEAKING`, sparisce 2 s dopo `max(fine_parla_ts, sottotitolo_ts)` |
| 6 | Muto | Solo nella tray (scelta tua, non un problema) |
| 7 | Altrimenti | Nascosta |

Il bordo è indipendente dall'isola: segue solo la fase (ascolto/pensa/parla), sempre, tranne con `mic_assente`.

**Schermo intero** (`state.pc_state.is_fullscreen`): bordo invariato; isola senza sottotitoli (solo righe 1-4), per non coprire video e giochi.

**Fatto quando:** nessun `set_status` né `UI_COLOR_` nel codice; i test di `scegli_vista`, dei sottotitoli e della fase `THINKING` (elencati in fase 5) verdi.

---

## Fase 3 — Le sovrimpressioni dentro UNO

**Istruzioni.**
1. **`uno/ui/status_ui.py`** diventa il coordinatore:
   - `tk.Tk()` creato e subito `withdraw()`: invisibile, serve per il ciclo e per i `Toplevel`.
   - Due `Overlay` (bordo, isola) creati in `__init__`, `escludi_da_cattura()` su entrambi.
   - `_tick`: a 30 fps solo quando qualcosa è visibile o in animazione; altrimenti un controllo ogni 250 ms (oggi gira a 30 fps sempre).
   - Ogni tick: aggiorna il registro "da quando" di `mic_off`/`mic_assente` (vedi fase 2.1) e `fine_parla_ts` al cambio di fase, poi `vista = scegli_vista(...)`, poi `disegno.bordo(...)` / `disegno.isola(...)` e `overlay.mostra(...)` o `nascondi()`. Ridisegnare l'isola solo se la vista o l'animazione cambia (cache dell'ultimo frame).
   - Tolti: canvas, cerchio, anello, barra, `muted_var`/`mic_off_var` (passano alla tray), confronti di colori.
   - Popup WYHIWR: stesso codice, cambia solo la posizione (centrato sotto l'isola invece che sotto il pallino).
2. **Posizione:** isola centrata in alto nell'area di lavoro del monitor principale, 10 px dal bordo; bordo sopra la barra delle applicazioni. Ricalcolo ogni 2 s (barra spostata, risoluzione cambiata) e su `WM_DISPLAYCHANGE` se comodo.
3. **Chiusura:** `request_quit` chiude prima le sovrimpressioni (`Overlay.chiudi`), poi Tk. Aggiungere l'hook in `main.py` come oggi.

**Fatto quando:** UNO acceso mostra bordo e isola come nel laboratorio; nessun pallino.

---

## Fase 4 — Icona nella tray al posto del menu del pallino

**Istruzioni.**
1. Nuovo `uno/ui/tray.py` con `pystray.Icon` su un thread proprio (`run_detached()` o thread daemon `uno-tray`).
2. Icona 32×32 disegnata con Pillow: cerchio grigio a riposo; con muto → barrato grigio; con `mic_off`/`mic_assente` → barrato rosso; con errore → punto rosso. Aggiornata solo al cambio (non a 30 fps).
3. Menu (stesse voci di oggi): Muto ✓, Microfono spento ✓, Microfono…, Comandi consentiti…, Apri log, —, Esci.
   - Le voci con spunta leggono `state.muted` / `state.mic_off` (`checked=lambda item: state.muted`).
   - "Microfono spento" **emette `"mic_toggle"`** su `state.event_bus` (`emit_threadsafe`, come la hotkey) invece di scrivere `state.mic_off`: così passa da `_handle_mic_toggle`, che interrompe anche la conversazione in corso. Il menu Tk di oggi scrive il flag direttamente e questo non succede.
   - **Le callback di pystray girano nel thread della tray:** per aprire dialoghi Tk mettere una richiesta in una coda letta da `_tick` (mai chiamare Tk da quel thread).
4. Tooltip dell'icona: stato attuale + condizioni attive, es. "UNO · Quota Gemini finita (14:32)". **Tagliato a 120 caratteri** (Windows ne accetta 128 in `szTip`).
5. **Chiusura:** `tray.stop()` nello shutdown (hook in `main.py`), altrimenti resta un'icona fantasma nell'area di notifica finché non ci passi sopra col mouse.
6. Suggerimento a te dopo l'installazione: trascinare l'icona fuori dal menu `^` per tenerla sempre visibile.

**Fatto quando:** tutte le voci del vecchio menu funzionano dalla tray; Esci chiude UNO pulito.

---

## Fase 5 — Pulizia, configurazione, test, documenti

1. **`config.py`:** tolti `UI_COLOR_*`, `UI_SIZE`, `UI_PULSE_GAIN` (sostituito). Aggiunti:
   ```python
   UI_COLORI = {"ascolto": "#33D1FF", "pensa": ("#9C7CFF", "#4FC3FF"), "parla": "#3D7BFF",
                "conferma": "#FFB300", "avviso": "#FF9800", "errore": "#FF3B30"}
   UI_BORDO_ALTEZZA = 14          # px a 96 DPI
   UI_PENSA_VARIANTE = "A"        # scelta in fase 1
   UI_GUADAGNO_VOLUME = 8.0
   UI_SOTTOTITOLI = True          # False: l'isola non mostra mai cosa dice UNO
   UI_ISOLA_IN_ASCOLTO = False
   ```
2. **Piano A-H:** in `docs/piano_fasi_a_h.md`, fase E3, la voce F45 ("pallino arancione lampeggiante + tooltip") diventa "condizione `avviso` nell'isola + tooltip della tray"; la voce del pallino in B (riga ~463) va segnata come superata; in F67 ("arresto d'emergenza", riga ~643) "pallino grigio" diventa "bordo e isola spenti".
3. **Test automatici** (nuovo `tests/test_indicatore.py`):
   - `scegli_vista`: tabella di casi (ogni riga delle regole dell'isola, priorità tra condizioni, compattazione dopo 5 s, sottotitolo che sparisce dopo 2 s, schermo intero senza sottotitoli, bordo spento con `mic_assente`).
   - `segnala`/`risolvi`: da più thread insieme, nessuna eccezione, stato coerente.
   - `disegno.bordo` / `disegno.isola`: forma e `dtype` giusti; alpha premoltiplicato (`rgb <= a` ovunque); **bordi lisci** = sul contorno della pillola esistono valori di alpha intermedi (tra 10 e 245); stesso input → stesso output.
   - `solo_audio`: gli eventi `"testo"` finiscono in `state.sottotitolo`, l'audio passa invariato; il sottotitolo si azzera al primo testo della risposta successiva, non prima.
   - Fase: `THINKING` tra fine parlato e primo audio; **nessun** `THINKING` se non hai parlato o c'è stata un'interruzione.
   - `tool_in_corso` a `True`/`False` attorno a un tool, senza che `state.phase` esca da `SPEAKING`.
   - `scegli_vista`: isola ambra con `wyhiwr_attivo=True` anche se la fase è `LISTENING`; sottotitolo ancora visibile durante un `SPEAKING` lungo con `sottotitolo_ts` vecchio.
   - `wakeword.py` senza modelli e con `WAKEWORD_ENABLED` → condizione `wakeword_ko` presente.
   - Tray: la voce "Microfono spento" emette `mic_toggle` (callback chiamata a mano, bus finto).
   - Nessun riferimento rimasto: `grep` di `set_status` e `UI_COLOR_` in `uno/` vuoto (test che legge i sorgenti).
   - `overlay_win32` e `tray` non si testano in automatico (servono Windows e uno schermo): coperti dalla prova manuale.
4. **Prova manuale** (aggiungere a `docs/checklist_pre_uso.md`):
   - [ ] F8 → bordo azzurro che pulsa con la voce; a fine frase "pensa"; poi blu con sottotitolo nell'isola.
   - [ ] Staccare la rete e parlare → isola arancione "Senza rete", poi compatta; rete tornata → sparisce dopo il primo turno riuscito.
   - [ ] Microfono spento dalla tray → isola "Microfono spento" poi compatta; icona tray barrata rossa.
   - [ ] Azione con conferma → isola ambra e popup centrato sotto.
   - [ ] Video a schermo intero mentre UNO parla → bordo sì, sottotitolo no.
   - [ ] `Win+Shift+S` mentre l'isola è visibile → l'isola non c'è nello screenshot.
   - [ ] Scala Windows 125% / 150% → misure proporzionate, bordi lisci.
   - [ ] Esci dalla tray → chiusura entro 8 s, nessun processo residuo.
5. `uv run pytest -m "not network and not slow" -q`, `graphify update .`, commit `feat(ui): indicatore a bordo luminoso e isola`.

---

## Ordine, dimensioni, rischi

| Fase | Contenuto | Stima | Dipende da |
|---|---|---|---|
| 0 | Prova finestre layered | ½ giorno | — |
| 1 | Laboratorio + scelta "pensa" | ½-1 giorno (+ il tuo giudizio) | 0 |
| 2 | Fasi e condizioni | ½ giorno | — (si può fare in parallelo a 0-1) |
| 3 | Sovrimpressioni in UNO | ½ giorno | 1, 2 |
| 4 | Tray | ½ giorno | 3 |
| 5 | Pulizia, test, prova | ½ giorno | 4 |

**Rischi e risposte.**
- *Tk e le finestre Win32 nello stesso thread non convivono bene* → emerge in fase 0; piano B PySide6.
- *Perdite di oggetti GDI* (DIB e DC non liberati a ogni frame) → riuso del DIB finché la misura non cambia; controllo "Oggetti GDI" in Task Manager nella prova di 10 minuti.
- *La barra delle applicazioni passa davanti al bordo* → `in_primo_piano` ogni 500 ms; il bordo sta *sopra* la barra, non dentro, quindi la sovrapposizione è minima.
- *`WDA_EXCLUDEFROMCAPTURE` non disponibile* → richiede Windows 10 2004+; sul tuo Windows 11 c'è. Se fallisce si logga e basta.
- *Rapporto con le fasi D-H:* questo lavoro tocca `state.py`, `orchestrator.py` e `live.py` solo nei punti di stato (fase 2). Conviene farlo **prima** della Fase D o tra due fasi, non in mezzo, per non sovrapporre modifiche agli stessi file.

---

## Valori scelti in fase 1

- Variante "pensa": `"A"` (Cometa morbida; Convergenza percepita più come transizione "ho finito di pensare, comincio a parlare")
- Colori: palette di default (`#33D1FF`, `(#9C7CFF, #4FC3FF)`, `#3D7BFF`, `#FFB300`, `#FF9800`, `#FF3B30`)
- Altezza bordo / intensità: `UI_BORDO_ALTEZZA = 28`, `intensita = 1.50`
- Velocità animazioni: `velocita = 1.00`
