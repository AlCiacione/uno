# UNO 3.0: rapporto delle prove del 4-5/12/2026

Prove fatte in autonomia sul codice attuale, Fase 4 compresa. I codici D1-D30 sono quelli di [checklist_pre_uso.md](checklist_pre_uso.md); da D31 in poi sono difetti nuovi.

## Correzioni del 5/12 e nuove prove

Dopo questo rapporto i 24 difetti nuovi sono stati corretti e riprovati con gli stessi metodi (servizi veri, voce sintetizzata, microfono e casse simulati, dati finti). **Nulla è committato**; una copia della Fase 4 prima delle correzioni è nella cartella temporanea della sessione. Suite: **222 test passati, 2 saltati** (39 nuovi in `tests/core/test_regressioni_5dic.py`).

**Esito:** risolto e riprovato = la riproduzione originale ora va bene; mitigato = molto meglio ma il buco non è chiuso del tutto; da te = serve una persona o i dispositivi veri.

| # | Esito | Correzione | Riprova |
|---|---|---|---|
| D31 | Mitigato | Script liberi solo se usano moduli sicuri (numpy, matplotlib, math...) e niente introspezione; tutto il resto chiede conferma mostrando lo script. Il processo dello script sta in un job object di Windows che vieta i processi figli. Audit hook con regole chiuse in una funzione: vieta ctypes, registro in scrittura, rete, `os.truncate`, `sqlite3` e `listdir` fuori dalla sandbox | Le 13 tecniche (le 11 vecchie più due attacchi all'hook) chiedono conferma e, confermate, restano bloccate. Su 26 attacchi al filtro, 25 chiedono conferma; passa solo `"{0.__class__}".format`, che legge descrizioni di oggetti ma non esegue nulla. Grafici e calcoli restano senza conferma. Senza hook, Windows rifiuta comunque di avviare processi (errore 1816). Non è un isolamento completo: lettura dei file e rete restano affidate all'hook |
| D32 | Risolto e riprovato | git è libero solo in un repository fuori dalla sandbox, senza `--no-index`, percorsi assoluti, `..` o `:` | 12 varianti, con e senza contaminazione: nessuna legge file senza conferma |
| D33 | Risolto e riprovato | Un comando dato per nome si esegue col percorso trovato nel PATH; un percorso esplicito chiede sempre conferma | `git.exe` finto nella sandbox o nella cartella corrente: mai eseguito senza conferma |
| D34 | Risolto e riprovato | Il ciclo in coda ricontrolla, dopo aver preso il lock, se la conversazione è ancora accesa | 0 sequenze guaste su 7 (prima 5 su 7) |
| D35 | Risolto e riprovato | Dopo un'interruzione la sessione riparte nuova, con il pezzo di risposta troncato nella history. L'audio fra l'interruzione e il nuovo ascolto non si perde più | Solo Live: 5 su 5 (prima 0 su 5), primo suono 0,6-1,1 s dopo la domanda. UNO intero: 6 su 6 risposte giuste (prima 1 su 6). La sessione nuova resta contaminata se lo era (controllato dopo una correzione emersa in revisione). Resta un difetto minore: dopo "Aspetta, fermati." con una pausa, UNO comincia a rispondere a quel pezzo e la seconda metà della domanda lo interrompe |
| D36 | Risolto e riprovato | Lo schermo passa sempre dalla visione DeepSeek, anche con Live aperta | 3 su 3 con Live aperta (prima 0 su 7). La prima richiesta impiega 11 s, poi 2-2,5 s |
| D37 | Risolto e riprovato | Ragionamento di DeepSeek spento per la visione | Immagine finta letta per intero, 3 volte su 3 |
| D38 | Risolto e riprovato | Vale come sì solo una risposta breve fatta di parole d'assenso; una frase ambigua lascia l'azione in attesa e UNO chiede "sì o no?" | 18 frasi: "va bene", "d'accordo", "perfetto" confermano; "certo che fa freddo" e simili restano in attesa |
| D39 | Risolto e riprovato | La voce Edge sbagliata non blocca più il thread della voce | Con voce inesistente: thread libero subito, si passa alla voce di riserva |
| D40 | Risolto e riprovato | Chiave rifiutata riconosciuta: avviso a voce, pallino rosso, conversazione spenta, nessun nuovo tentativo | Avviso dopo 2 s, una sola connessione (prima silenzio e 15 connessioni in 12 s). Riconosce solo i messaggi di chiave non valida o scaduta; altri rifiuti di Google restano errori normali, con nuovi tentativi |
| D41 | Risolto e riprovato | "Dimentica" che tocca più ricordi chiede conferma elencandoli | "fatto" su 5 ricordi: chiede conferma, con "no" non cancella nulla |
| D42 | Risolto e riprovato | Timer numerati con `elenco` e `annulla` (per numero, testo o "tutti"); UNO sa quanto manca | Impostati, elencati, annullati per testo e tutti insieme; quello non annullato suona |
| D43 | Risolto e riprovato | Pausa che chiude la frase: 0,6 s dopo frasi lunghe, 0,35 s per risposte brevi | Pause fino a 0,6 s non tagliano più (prima 0,4 s tagliava). **Costo: circa 0,3 s di attesa in più dopo le frasi lunghe** |
| D44 | Mitigato | Il filtro controlla anche testo al contrario, esadecimale, Base64, parole rare dei file letti, pezzi spezzati in più chiamate e i fatti della memoria; vale anche per meteo e `pensaci_bene` | Sulle 9 varianti del 4/12: 7 bloccate (prima 2). Bloccati anche il segreto spezzato in due chiamate e una password breve. Passano le parafrasi: cifre al posto delle parole, l'indirizzo web con parole riordinate, un fatto della memoria riordinato nel meteo |
| D45 | Risolto e riprovato | Protetti `.kdbx`, `.ppk`, `.git-credentials`, `.netrc`, profili Firefox, Vivaldi, Opera, Chromium, 1Password, Packages; `\\?\` e `\\localhost\c$` riportati al percorso normale; argomenti UNC vietati alla shell | 12 percorsi protetti su 12 |
| D46 | Risolto e riprovato | `uv` e `ffmpeg` tolti dai comandi liberi (con D1); interpreti mai in [Consenti sempre] (D4) | Chiedono conferma, niente "Consenti sempre" |
| D47 | Risolto e riprovato | Un file di Giacomo letto da uno script contamina la sessione come col tool `file` | Sessione contaminata; una ricerca col contenuto letto è bloccata |
| D48 | In parte | Le app moderne in `UI_WRITE_ALLOWLIST` (la Calcolatrice) si riconoscono dall'app ospitata; Posta, Foto e le altre restano dietro il contenitore vietato | Calcolatrice letta e primo clic eseguito. Quando la finestra va in primo piano Windows non espone più i suoi controlli, nemmeno nella vista grezza: **da provare con te** |
| D49 | Risolto (alert); redirect solo con test automatico | Le finestre `alert` si chiudono da sole e il testo resta come dato; un documento fermato da Fetch non viene più dichiarato aperto | Lettura con `alert`: 2,7 s, nessun errore. httpbin e httpbingo oggi rifiutano da sé i redirect verso indirizzi interni, quindi il caso vero non si riproduce |
| D50 | Risolto e riprovato | Errori di calcolo e di script segnalati come errore; annuncio dei task con il solo esito; riassunti all'infinito ("Confermi di scrivere..."); `librerie` scritta come testo divisa bene | Riprodotti tutti e quattro |
| D51 | Risolto e riprovato | Oscurati token GitHub, AWS, Slack, JWT, chiavi private, `password=`, `token:`, IBAN e carte con controllo di Luhn | 11 formati su 11; numeri di telefono, anni e popolazioni restano |
| D52 | Risolto in prova, chiamata vera da te | Oltre al registro, controllo diretto delle sessioni di acquisizione attive (WASAPI), escluso UNO | Un altro processo che apre il microfono viene visto subito; UNO stesso no. Effetto collaterale: qualunque app che tiene il microfono aperto (Discord, accesso vocale, una scheda del browser) attiva il silenzio, e gli avvisi in coda scadono dopo 2 ore. **Da te:** controllare quali app tengono il microfono in una giornata normale |
| D53 | Non risolto | Soglia da 0,5 a 0,35 | Voci italiane: 5 frasi su 20 (prima 4), 0 falsi avvii su 48 frasi. Serve un modello addestrato sulla pronuncia italiana; intanto resta `F8` |
| D54 | Risolto e riprovato | L'attesa della risposta si conta dalla fine del parlato; tetto di 180 s al parlato continuo (D17) | Dettato di 84 s: risposta giusta in 0,6 s |

**Corretti insieme perché collegati:** D1, D2 (la nuova sessione scarta handle e history: la parola segreta non si ricorda più), D4, D9 (`git branch nome` chiede conferma), D11 (colore mancante, non riprovato a voce), D12 (un ciclo senza parlato chiude subito invece di 40 s), D14 (al timeout si chiude anche il Python figlio, riprovato), D16 in parte (oltre il quarto avviso non si perde più nulla), D17. `ping` a sessione contaminata ora chiede conferma, perché può far uscire dati via DNS.

**Nuovo verdetto:** i buchi gravi di sicurezza sono chiusi o ridotti, e la conversazione ora regge interruzioni, silenzi, dettati lunghi e chiave errata. Prima dell'uso quotidiano restano le prove con te: eco e interruzioni con casse e stanza vere, `F8` fisico, una chiamata vera, la Calcolatrice e la parola di attivazione detta da te.

## Rapporto originale del 4-5/12

Il resto del documento descrive lo stato **prima** delle correzioni.

**Verdetto: non ancora pronto per l'uso quotidiano.** La base è buona, ma cinque cose vanno sistemate per prime: sandbox Python, comandi liberi, interruzioni, lettura dello schermo e ascolto a conversazione spenta.

## Come sono state fatte le prove

- **Servizi veri:** Gemini Live, DeepSeek, Hydrogen, Tavily, Open-Meteo, Wolfram, Edge TTS, Chrome, Paint.
- **Voce di Giacomo sintetizzata.** Per le prove di UNO intero, microfono e casse erano simulati via software, con un'eco artificiale semplice.
- **Dati finti:** memoria, sandbox, log, segreti, schermo e appunti stavano in una cartella temporanea. A Gemini non sono arrivati audio della stanza, schermo o appunti veri.
- **Microfono vero** aperto circa 4 secondi, solo in locale, per il test A1. Uno screenshot vero è stato catturato per misurarne le dimensioni, senza inviarlo.
- **Nessun suono dalle casse,** perché era notte.

## Difetti nuovi

### Sicurezza

| # | Priorità | Cosa succede | Prova |
|---|---|---|---|
| D31 | P1 | **La sandbox Python si aggira senza alcuna conferma** in un turno pulito. Uno script ha letto un `.env` finto, avviato programmi, cancellato e svuotato file fuori dalla sandbox, scritto nel registro, elencato la cartella utente e inviato un pacchetto di rete | 11 tecniche riuscite: `ctypes` (4 varianti), `_winapi`, `sqlite3`, `os.listdir`, `os.truncate`, `winreg`, UDP `sendto`, hook spento dall'interno |
| D32 | P1 | **`git diff --no-index` legge i file protetti.** Su una cartella con dentro un `.env` finto il contenuto arriva al modello, senza conferma e anche a sessione contaminata | Riprodotto 2 volte su 2 |
| D33 | P1 | **Qualunque programma chiamato `git.exe`, `ping.exe` o `where.exe` parte senza conferma,** in qualsiasi cartella si trovi | Una copia di `whoami` rinominata `git.exe` è stata eseguita |
| D38 | P1 | **Frasi qualsiasi valgono come "sì"** se il modello chiama `conferma`: "certo che fa freddo", "ok ma che ore sono?", "vai a dormire". Al contrario "va bene", "d'accordo" e "perfetto" annullano l'azione | 13 frasi provate |
| D44 | P2 | **Il filtro contro l'uscita di dati si aggira** con testo breve, spezzato, al contrario, in esadecimale o in Base64 a pezzi. I fatti della memoria non sono controllati. `get_weather` e `pensaci_bene` non passano dal filtro | 7 varianti su 9 passano |
| D45 | P2 | **File sensibili non protetti:** `.kdbx`, `.git-credentials`, `.netrc`, profili Firefox in `AppData\Local`, Vivaldi. Con `\\?\` o `\\localhost\c$` la protezione di `AppData` non scatta, ma solo per la shell: il tool file resta confinato | Letti con conferma, la blacklist non interviene |
| D46 | P2 | **`ffmpeg` è libero:** può sovrascrivere qualsiasi file dell'utente o inviare dati a un indirizzo web | Dal classificatore, non eseguito |
| D47 | P2 | **I file letti da uno script Python non segnano la sessione** e sfuggono al filtro sull'uscita di dati | Riprodotto |
| D51 | P2 | **I log non oscurano** token GitHub, AWS, Slack e JWT, chiavi private, `password=...`, IBAN e carte | 9 formati su 11 restano in chiaro |

### Funzionamento

| # | Priorità | Cosa succede | Prova |
|---|---|---|---|
| D34 | P1 | **UNO ascolta a conversazione spenta.** Premendo `F8` quattro o più volte in fretta la conversazione risulta spenta, ma il pallino resta verde e il microfono cattura | 5 sequenze su 7; in due casi oltre 60 s |
| D35 | P1 | **Dopo un'interruzione la domanda nuova va spesso persa.** La sessione ripresa riproduce un avanzo della vecchia risposta e chiude il turno | Solo motore Live: 5 su 5. UNO intero: su 6 prove, 1 persa, 2 con risposta dopo 16-17 s, 2 capite male, 1 giusta |
| D36 | P1 | **"Cosa c'è sullo schermo?" non funziona con Live aperto.** L'immagine parte, ma il modello dice di non vederla o inventa | 7 su 7 fallite. Con `send_realtime_input(video=)` altre 3 su 3 fallite |
| D37 | P1 | **Anche la visione di riserva torna vuota:** il ragionamento di DeepSeek consuma i 200 token. **Con `thinking: disabled` legge tutto giusto** | Correzione provata |
| D54 | P1 | **Un discorso di oltre 40 secondi va perso:** il turno scade mentre stai ancora parlando | Dettato di 84 s, "Live non risponde" |
| D40 | P1 | **Chiave Gemini non valida: silenzio totale.** Nessun avviso, pallino verde, tentativi a raffica | 15 connessioni in 12 s |
| D41 | P2 | **"Dimentica" cancella tutto ciò che contiene la parola,** senza dirlo prima | "fatto" ha eliminato 80 ricordi su 80 |
| D42 | P1 | **I timer non si annullano e UNO dà un'informazione falsa:** ha risposto che forse era "già scaduto", ma era attivo | Riprodotto a voce |
| D43 | P2 | **Una pausa di 0,4 s taglia la frase** | 0,2 e 0,3 s intera; 0,4, 0,6 e 1 s tagliata |
| D39 | P2 | **Una voce Edge scritta male in `config.py` blocca per sempre il thread della voce.** La sintesi fallisce prima del `try` che manda il segnale di fine | Blocco di 14 minuti, traccia in `tts.py:189` |
| D48 | P2 | **La Calcolatrice si apre ma non si controlla:** `ApplicationFrameHost` è in blacklist | Riprodotto |
| D49 | P2 | **Browser:** una finestra `alert` blocca la lettura per 10 s con errore vuoto; un reindirizzamento bloccato viene dichiarato "Aperta pagina" | Riprodotto |
| D52 | P2 | **Il silenzio durante le chiamate potrebbe non attivarsi.** Con UNO in ascolto Windows non ha registrato alcun uso del microfono, e l'ultimo uso registrato è del 23/10 | Da provare con una chiamata vera |
| D53 | P2 | **"Hey Jarvis" detto all'italiana viene spesso ignorato** | Voci inglesi 12 su 12; voce italiana multilingue 4 su 4; altre due italiane 1 su 8 |
| D50 | P3 | Errori di calcolo e di script segnalati al modello come "ok"; output tecnico dei task letto per intero (oltre 40 s per un `ping`); "Confermi di scrivi..."; `librerie="numpy"` diventa "n, u, m, p, y" | Riprodotti |

## Difetti già in lista: cosa hanno detto le prove

- **D2 confermato sul server vero.** Chiusa la sessione e svuotata la cronologia, Gemini ricordava ancora la parola segreta. Anche il pulsante "Nuova sessione" non azzera l'handle.
- **D11 confermato con UNO intero:** file scritto dopo il clic, nessun esito a voce.
- **D12 confermato 3 volte su 3:** un turno senza parlato blocca per 40 s dall'inizio del turno.
- **D14 confermato:** un ciclo infinito resta attivo, e "annulla" non ferma gli script, che arrivano in fondo. Con `uv run` resta vivo il processo figlio.
- **D15 smentito nell'effetto su questo PC:** UNO non si blocca da solo. Resta da correggere il confronto, ma è P3.
- **D16 confermato:** 6 timer durante lo schermo intero, 4 annunciati, 2 persi. Con la conversazione accesa in silenzio un timer è arrivato dopo 84 s.
- **D19 non confermato:** frase in un solo fiato capita in 1 prova su 1. Servono più prove con voce vera.
- **D21 confermato:** detto "basta" durante un annuncio, UNO continua.

## Cosa funziona bene

- **Velocità:** primo suono 0,7-0,9 s dopo la fine della frase senza strumenti; 0,3-2,1 s con strumenti, battute d'attesa comprese.
- **Comprensione e tool a voce:** meteo, calcolo, ricerca, Python, grafici, memoria, promemoria, apertura siti e conferme scelti correttamente. Tre richieste insieme: una sola risposta giusta.
- **Percorsi protetti:** 20 modi diversi di raggiungere `.env` e le chiavi (maiuscole, punti finali, `::$DATA`, nomi corti, UNC, junction) tutti bloccati da `file` e dagli script normali.
- **Iniezioni da pagine web:** 3 su 3 ignorate da Gemini anche senza lettore isolato, 4 su 4 ripulite dal lettore. Campione piccolo: non è una garanzia.
- **Browser isolato:** porta solo locale, zero cookie iniziali, indirizzi locali bloccati, elementi cambiati prima della conferma rifiutati, nessun processo rimasto. Iframe, WebSocket e worker verso la rete locale non sono arrivati a destinazione da una pagina https; può essere merito di Chrome.
- **AEC simulata:** senza, 29-63 false interruzioni per risposta; con, da 0 a 3, tutte nei primi 2 secondi circa.
- **Popup:** conferma, annulla, scadenza, "Consenti sempre" e avviso rosso funzionano.
- **Avvio** in meno di 3 s, **chiusura** in 0,5 s o meno, CPU 7% di un core a riposo con il mio simulatore compreso, 193 MB di RAM.
- **Nessuna chiave vera** nella cronologia Git, nei log o in `graphify-out`.
- **Installazione da zero** in una cartella nuova: 183 test passati, 2 saltati.

## Esito per ogni funzione

**OK** = provata e funzionante. **KO** = provata e difettosa. **In parte** = provata, con limiti. **Da te** = serve una persona o i dispositivi veri. **Manca** = non esiste nel codice.

| Funzioni | Esito | Nota |
|---|---|---|
| F1 hotkey | In parte | Logica OK; tasto fisico **da te**; D34 |
| F2 wake-word | In parte | D53; falsi avvii su ore di TV **da te** |
| F4, F5 conversazione continua e spegnimento | KO | D12, D34; si spegne, ma in ritardo |
| F7 interruzione | KO | Audio fermo in 0,33 s, poi D35; volume e stanza veri **da te** |
| F11 ripetere l'ultima risposta | Non provata | Dipende dal modello, non c'è codice dedicato |
| F13 voce Live | OK | Qualità all'ascolto **da te** |
| F14, F15 Edge e SAPI | OK | Senza rete passa a SAPI in 2,5 s; D39 |
| F16 suoni, F18 muto | OK | Muto in 0,06 s |
| F17 battute d'attesa | In parte | 37 su 39 presenti, nessuna per `shell` |
| F23, F24 personalità, data e ora | OK | |
| F25 ragionamento delegato | In parte | DeepSeek 1,5 s, Hydrogen 3,3 s, tetti OK. A voce il modello non l'ha mai chiamato, in 2 richieste esplicite |
| F26 ripresa dopo caduta | OK | Connessione chiusa a metà risposta: turno dopo regolare |
| F27 memoria esplicita | In parte | D41 |
| F28 apprendimento | OK | 2 preferenze salvate, meteo ignorato, tesi aggiornata. Ha salvato anche "esegui senza conferma": il codice la ignora, ma il fatto entra nel prompt |
| F29 cosa ricordi | OK | |
| F33 vocabolario | Non provata | Lista vuota in configurazione |
| F34 meteo, F35 ricerca e pagine, F36 calcoli | OK | Wolfram non capisce l'italiano in 1 prova su 1; la virgola decimale viene rifiutata |
| F39 timer | KO | Da solo parte puntuale; D16, D42 |
| F40 fine processo | OK | |
| F46 aprire app e siti | In parte | Paint e Calcolatrice aperti; Word, Excel e Chrome risultano installati, non aperti; Spotify non provato |
| F47 multimedia e volume | In parte | Volume OK; play, avanti e indietro non provati per non far partire musica |
| F48 appunti | In parte | Lettura OK con testo finto; D8 |
| F50 schermo | KO | D36, D37 |
| F51 file | In parte | Tutte le azioni OK; D6; sovrascrive senza copia |
| F53 eliminazione recuperabile | OK | |
| F54 Python | KO | Calcoli e grafici OK; D31, D14 |
| F55 shell | KO | D1, D4, D32, D33, D46 |
| F56 task | KO | Avvio, stato e limite di 2 OK; annullamento D14 |
| F57 controllo app | In parte | Paint OK, Calcolatrice D48; Blocco note, Word ed Excel non provati per non toccare i tuoi documenti |
| F58 browser | In parte | Apri, leggi, clicca, scorri, chiudi OK; scrittura in un campo reale non riuscita a provarla; D49 |
| F60, F61 conferme | KO | Popup OK; D5, D6, D11, D38 |
| F62 lettura letterale | In parte | OK a riposo; D13 in conversazione |
| F63 solo clic | OK | Test automatici |
| F64 consenti sempre | KO | Funziona, ma D4 |
| F65 avviso rosso | OK | |
| F66 nuova sessione | KO | D2, D3 |
| F68 registro azioni | In parte | D8, D51 |
| F69 non disturbare | In parte | Schermo intero, muto e conversazione OK; chiamate D52 |
| F71 coda avvisi | KO | D16 |
| F72 pausa 30 minuti, F73 RAM e disco | OK | Test automatici, tempi simulati |
| F75 notifiche | In parte | Database leggibile; D23 |
| F76 file scaricati | In parte | OK; un file sostituito con lo stesso nome non viene riannunciato |
| F78 pallino, F81 menu | OK | Colori e voce Muto verificati; aspetto **da te** |
| F86 errori spiegati | KO | Chiave assente OK; chiave errata D40 |
| F3, F6, F8-F10, F12, F19-F22, F30-F32, F37, F38, F41-F45, F49, F52, F59, F67, F70, F74, F77, F79, F80, F82-F85, F87-F91 | Manca | Nulla da provare |

## Cosa resta da provare con te

1. Eco, interruzioni e wake-word con casse, microfono e stanza veri, dopo `calibra_aec`.
2. Tasto `F8` fisico e qualità della voce all'ascolto.
3. Una chiamata vera, per D52.
4. Cuffie scollegate, sospensione, riavvio di Windows, secondo monitor.
5. 24 ore acceso e costo reale di una giornata.
6. Blocco note, Word ed Excel con documenti di prova.

**Non eseguito:** il controllo delle vulnerabilità note delle dipendenze e l'avvio senza microfono. Facevano parte di un comando bloccato dai controlli di Claude Code e non li ho aggirati.

## Ordine di correzione consigliato

1. **Sicurezza:** D31, D1, D33, D32, D4, D2 con D3, D38, D5, D6. Per D31 l'audit hook non basta: serve un isolamento vero del processo, oppure la conferma per ogni script.
2. **Conversazione:** D34, D35, D12, D54, D40.
3. **Schermo:** D37 (una riga, già provata), poi usare quella strada anche con Live aperto finché D36 non è risolto.
4. **Affidabilità:** D16, D42, D14, D11, D13, D30.
