# UNO — Manifesto e North Star

> Questo documento definisce l'identità, i principi non negoziabili e l'orizzonte ideale (**North Star**) di UNO. È la bussola del progetto: serve a decidere *cosa* stiamo costruendo e *perché*, non i compromessi del singolo sprint. Il piano operativo corrente vive in [piano_fasi_a_h.md](piano_fasi_a_h.md).

---

## 1. Il Manifesto: dare una voce e una presenza al computer

UNO non è un chatbot dentro una finestra, né un "assistente vocale attivato da scorciatoia". L'obiettivo è **dare una voce e una presenza continua al computer stesso**: un'entità residente nel sistema operativo che percepisce cosa accade, conversa senza frizioni fisiche e interviene in modo utile — sia su richiesta, sia di propria iniziativa.

Un computer oggi è sordo, cieco al tuo lavoro e muto finché non clicchi nel punto giusto. UNO esiste per colmare quel vuoto: trasformare la macchina in un **socio silenzioso** che abita il PC insieme a te.

### I cinque principi non negoziabili

1. **Silenzio intelligente (la regola del 95%).**
   Il confine tra un PC "vivo" e un PC fastidioso è sottilissimo. Un assistente che commenta di continuo stanca in 48 ore. La vera sensazione di intelligenza arriva quando **tace il 95% del tempo** e apre bocca solo quando ha un'informazione davvero utile, un'anomalia reale da segnalare o una battuta secca al momento giusto.
2. **Zero frizione fisica.**
   Parlare a UNO deve essere naturale quanto rivolgersi a una persona nella stanza: nessun tasto da cercare, nessuna finestra da mettere a fuoco, nessuna cuffia obbligatoria, nessuna cerimonia di apertura o chiusura.
3. **Sovranità e fiducia deterministica.**
   Il computer è tuo, mai del modello. Privacy, confini di accesso, conferme prima di azioni irreversibili e difese contro contenuti ostili vivono nel codice e nel sistema operativo, mai come "buone intenzioni" scritte in un prompt. Devi poter delegare azioni reali sapendo che una pagina web, una mail o una notifica non potranno mai fargli eseguire un comando nascosto.
4. **Continuità, non sessioni usa-e-getta.**
   UNO non rinasce da zero ogni volta che gli parli. Ha un filo narrativo, senso del tempo, memoria di ciò che stai portando avanti e coscienza di cosa è appena successo sulla macchina.
5. **Personalità sobria e coerente.**
   Un socio lucido, pratico e asciutto — con un filo di ironia quando ci sta, mai servile, mai prolisso, mai teatrale. Se bastano quattro parole, non ne usa quaranta.

---

## 2. La North Star: come funziona il sistema ideale

Di seguito è descritto UNO nella sua forma compiuta: l'orizzonte verso cui ogni scelta architetturale converge, includendo capacità ambiziose e di lungo periodo.

### 2.1 Presenza vocale trasparente e naturale
* **Ascolto in campo lontano, senza cuffie:** il PC distingue in ogni momento la tua voce dai rumori della stanza, dalla musica, da un video o dal proprio audio in uscita, con cancellazione dell'eco perfetta e nessuna auto-attivazione.
* **Riconoscimento del parlante (*speaker identity*):** UNO sa quando stai parlando *tu* e quando invece sta parlando qualcuno alla TV, in chiamata o nella stanza accanto. Ignora le voci altrui e risponde solo a te, senza nemmeno richiedere sempre la parola chiave quando la conversazione è viva.
* **Ritmo umano del dialogo:** capisce la differenza tra una pausa per pensare e la fine di una frase; non ti taglia mai la parola mentre ragioni a voce alta. Se invece lo interrompi a metà risposta (*barge-in* sotto i 200 ms), si ferma all'istante e raccoglie il cambio di rotta senza perdere il filo.
* **Voce adattiva al contesto:** asciutta e rapida mentre stai lavorando, più distesa quando chiacchieri o fai brainstorming, discreta (volume basso o solo testo sull'isola visiva) di notte o quando ci sono altre persone vicine.
* **Presenza visiva periferica:** nessuna finestra che ruba il focus. Un linguaggio visivo minimo ai margini dello schermo (luce, isola essenziale, micro-segnali) ti fa capire con la coda dell'occhio se sta ascoltando, riflettendo, lavorando in background o tenendo da parte qualcosa per te.

### 2.2 Percezione continua e comprensione profonda del contesto
* **Lettura semantica della situazione:** UNO non sa solo quale eseguibile è in primo piano; comprende *cosa stai facendo* — se stai debuggando codice, leggendo un paper, scrivendo un documento, modellando in 3D, giocando, guardando un film o parlando in call.
* **Vista su richiesta e memoria visiva breve:** puoi chiedergli "cos'era quel messaggio di errore di due minuti fa?" o "riprendi la tabella che stavo guardando prima di chiudere il PDF", senza dover fare screenshot a mano né rispiegare il contesto da zero.
* **Zone d'ombra inviolabili:** password manager, home banking, finestre in incognito, chiavi, credenziali e app private sono invisibili per costruzione — mai letti, mai inviati, mai memorizzati.
* **Senso dello stato dell'utente:** riconosce quando sei in *deep work* (e fa da scudo contro ogni interruzione), quando sei assente dalla scrivania, quando sei appena tornato dopo ore, o quando sei incagliato sullo stesso errore da troppo tempo.

### 2.3 Memoria viva: identità, episodi e procedure
La memoria ideale di UNO non è un elenco statico di righe, ma un sistema vivo a tre livelli:
* **Memoria personale (chi sei):** gusti, abitudini, stile comunicativo, strumenti preferiti, contatti importanti, cose che detesti. Si aggiorna con naturalezza mentre parlate, senza che tu debba dire "ricordati questo".
* **Memoria episodica di lavoro (cosa stavamo facendo):** ricorda i tuoi progetti attivi, le decisioni già prese e i vicoli ciechi già esplorati (*"ieri avevi già provato quella configurazione e andava in timeout per colpa del proxy"*). Quando riapri un lavoro dopo giorni, UNO riprende dal punto esatto in cui lo avevi lasciato.
* **Memoria procedurale (come facciamo le cose qui):** impara routine e preferenze operative una volta sola. Puoi insegnargli a voce un flusso (*"quando ti dico 'modalità lavoro' apri il repo, metti DND sulle chat tranne X e controlla se ci sono build fallite"*) e lui lo trasforma in una procedura affidabile e ripetibile.
* **Oblio sano e controllo totale:** lascia decadere da solo i dettagli effimeri per non inquinare il contesto, e ti permette in qualsiasi momento di chiedere cosa ricorda su un tema, correggerlo o fargli dimenticare tutto all'istante.

### 2.4 Proattività chirurgica: il collega alla scrivania accanto
* **Triage intelligente del rumore:** osserva notifiche, email, chat, download, processi lunghi e stato hardware; filtra il 90% del rumore e porta a galla solo ciò che richiede davvero la tua attenzione.
* **Briefing al momento giusto:** mentre sei in chiamata, in gioco o concentrato, tace e raccoglie in silenzio. Appena torni libero, in una frase ti fa il punto (*"mentre eri in call è finita la simulazione senza errori e ti ha scritto Marco su WhatsApp"*), lasciando aperta una finestra naturale per rispondere subito a voce.
* **Anticipazione discreta a basso costo:** quando finisce un'operazione lunga, arriva un documento o scarichi un file, UNO può già prepararsi i punti chiave in background — così se chiedi "com'è andata?" risponde in mezzo secondo senza farti aspettare.
* **Sentinella tecnica:** nota anomalie concrete che a occhio sfuggono — disco che si sta riempiendo durante un export, un processo bloccato da mezz'ora sullo stesso step, batteria critica prima di una riunione, rete caduta — e ti avvisa prima che diventino un problema.

### 2.5 Azione nativa e orchestrazione autonoma sul sistema
* **Operatore esperto multi-step:** usa terminale, file system, script Python, applicazioni desktop native e browser come un tecnico capace. Non esegue solo comandi singoli: porta a termine interi obiettivi in sequenza.
* **Delega asincrona reale:** puoi affidargli compiti lunghi mentre fai altro (*"cercami questi tre datasheet, estrai le curve in un CSV, fai un grafico comparativo nella cartella del progetto e avvisami solo se trovi discrepanze"*). UNO lavora in background, gestisce i piccoli imprevisti, e ti chiama solo quando ha finito o quando incontra un vero bivio decisionale.
* **Co-pilotaggio in diretta:** mentre lavori su un software complesso (IDE, CAD, fogli di calcolo, browser, editor), UNO funge da terza mano vocale per micro-operazioni ripetitive, controlli incrociati, ricerche al volo o riordino file, senza farti staccare le mani da quello che stai facendo.
* **What You Hear Is What Runs (WYHIWR) e reversibilità:** per ogni azione sensibile, esterna o irreversibile (invio messaggi, modifiche fuori sandbox, comandi di sistema, operazioni sul browser), il sistema stesso — non il modello — ti dice letteralmente cosa sta per fare e attende il tuo via libera esplicito. Ogni operazione in corso è interrompibile all'istante, pulendo tutti i processi figli senza lasciare macerie.

### 2.6 Continuità oltre la scrivania
* **Una sola entità, più dispositivi:** l'identità, la memoria e il filo della conversazione non si fermano alla scrivania. Anche da telefono o auricolari puoi lasciare un'idea al volo, chiedere a che punto è un processo rimasto acceso sul PC, ricevere un avviso critico o far preparare qualcosa prima di rientrare — e ritrovare il contesto intatto quando ti risiedi davanti allo schermo.

### 2.7 Orizzonte tecnologico ideale
Nel punto d'arrivo ideale, UNO gira su:
* **Un modello multimodale nativo (audio + visione + ragionamento)** locale o ibrido completamente trasparente, con latenza end-to-end sotto i 250 ms, capace di percezione, voce e memoria interamente on-device, ricorrendo a modelli esterni solo quando serve conoscenza remota o potenza di ragionamento eccezionale.
* **Un bus semantico nativo del sistema operativo** che espone stato delle app, eventi, file e processi in modo strutturato senza fragile scraping di finestre.
* **Una sandbox a livello di sistema operativo** con permessi granulari per capacità e *taint tracking* nativo sul flusso dei dati, così che la sicurezza sia una proprietà fisica dell'ambiente di esecuzione e non un filtro aggiunto sopra.

---

## 3. Come usare questo documento

Ogni nuova funzione, refactor o compromesso tecnico di UNO deve passare una domanda semplice: **ci avvicina a questa North Star, o ci allontana trasformando UNO in un gadget rumoroso, lento o fragile?**

* Se una funzione aumenta la frizione, aggiunge rumore inutile o indebolisce i confini di sicurezza, non entra — anche se è tecnicamente "figa".
* Le scelte pragmatiche di oggi (modelli cloud, watcher leggeri, sandbox applicativa, fasi incrementali) sono i mattoni con cui si costruisce questa direzione un pezzo alla volta, senza mai perdere di vista il risultato finale.
