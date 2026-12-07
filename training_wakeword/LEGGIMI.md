# Addestrare "ehi uno" per UNO

Si addestra solo il classificatore finale di openWakeWord. I modelli `melspectrogram.onnx` e `embedding_model.onnx` di UNO restano quelli. Il risultato è un file `ehi_uno.onnx` che sostituisce `hey_jarvis_v0.1.onnx`.

## Link

- **Notebook Colab mantenuto (consigliato):** https://github.com/alfiedennen/openwakeword-colab-2026
- **Repository openWakeWord**, col notebook ufficiale `notebooks/automatic_model_training.ipynb` (secondo alcuni utenti oggi va corretto per partire): https://github.com/dscripka/openWakeWord
- **Voci Piper italiane** (paola-medium, riccardo-x_low): https://huggingface.co/rhasspy/piper-voices/tree/main/it/it_IT
- **Generatore di esempi Piper** usato dal notebook: https://github.com/rhasspy/piper-sample-generator
- **Guida per una lingua non inglese** (francese, stessa procedura): https://community.home-assistant.io/t/guide-train-a-custom-french-wake-word-for-home-assistant-with-openwakeword-colab/943111
- **Altri notebook della community:** https://community.home-assistant.io/t/colab-notebooks-to-train-your-custom-openwakeword-or-microwakeword/1026635
- **Colab:** https://colab.research.google.com. Per i vantaggi di Google AI Pro: Impostazioni → "Colab paid products" → "Upgrade to Google One". Basta anche la T4 gratuita.

## File in questa cartella

| File | A cosa serve |
|---|---|
| `frasi_positive.txt` | "ehi uno" e varianti |
| `frasi_negative.txt` | Frasi simili che non devono attivarlo. "uno" è frequentissimo in italiano: questi esempi evitano che la TV lo accenda |
| `genera_tts.py` | Genera i WAV sintetici con le 4 voci italiane di Edge, già a 16 kHz mono. 60 varianti per frase |
| `registra.py` | Registra la tua voce, una frase alla volta. Resta tutto sul PC finché non lo carichi tu su Colab |

## Passi

1. **Sul PC, con UNO chiuso:**

   ```
   uv run --no-sync python training_wakeword/genera_tts.py positive
   uv run --no-sync python training_wakeword/genera_tts.py negative
   uv run --no-sync python training_wakeword/registra.py positivi
   uv run --no-sync python training_wakeword/registra.py negativi
   ```

   Obiettivo: almeno 100 "ehi uno" tuoi, in posti, volumi e distanze diversi, e una ventina di negativi tuoi.

2. **Comprimi le cartelle** `positivi_tts`, `negativi_tts`, `positivi_miei`, `negativi_miei`, `negativi_conversazioni` e `negativi_parlato` in uno zip e caricalo su Google Drive (comando esatto al [passo 1 di Colab](#1-preparare-lo-zip-sul-pc)).

3. **Su Colab:** segui la sezione [Addestramento su Colab, passo per passo](#addestramento-su-colab-passo-per-passo) qui sotto.

4. **Scarica** `ehi_uno.onnx` e mettilo in `uno/audio/models/`.

5. **Non cambiare ancora `config.py`.** Passami il file: lo provo con voci italiane e frasi con "uno", scelgo la soglia e solo dopo lo collego.

## Se i risultati non vanno

- **Si attiva da solo:** aggiungi negativi tuoi e registrazioni di TV o podcast in italiano, poi riaddestra dando più peso ai negativi.
- **Non ti sente:** aggiungi registrazioni tue in condizioni diverse (distanza, rumore, stanchezza).

---

## Notebook italiano (dal 6/12): `train_wakeword_italiano.ipynb`

È il notebook che hai usato su Colab, adattato all'italiano e corretto dopo le prove del 6-7/12:
- frasi negative italiane;
- voci Piper paola e riccardo, 600 positivi ciascuna;
- voci libritts in inglese, solo 500;
- il peso dei negativi non raddoppia più da solo;
- un controllo ascolto prima di addestrare.

La cella per i nostri WAV (12b) è già dentro. Le modifiche, e cosa fa ogni cella, sono spiegate nella prima cella.

1. **Se hai registrato esempi nuovi, rifai lo zip** (comando nel [passo 1 di Colab](#1-preparare-lo-zip-sul-pc)). Poi su Drive, in "Trainind wakeword", **cancella il vecchio `ehi_uno_dati.zip` prima di caricare quello nuovo**.
2. **Colab → File → Carica blocco note** e scegli `training_wakeword\train_wakeword_italiano.ipynb`.
3. **Runtime → Cambia tipo di runtime → GPU** (L4 o T4) e, se c'è, RAM elevata.
4. **Esegui le sezioni in ordine, una alla volta.** Alla sezione 12a ascolta i 6 clip. Se una cella si ferma con un errore, mandami l'output.
5. **Durata:** in tutto 1,5-2,5 ore su T4, quasi tutte per i download della sezione 7.
6. **Mandami** il file `.onnx`, le ultime righe delle sezioni 14 e 15 e com'erano i 6 audio.

Le istruzioni sotto valgono per il notebook originale in inglese.

---

## Addestramento su Colab, passo per passo

Notebook: **`train_wakeword.ipynb`** di [openwakeword-colab-2026](https://github.com/alfiedennen/openwakeword-colab-2026).

[Apri direttamente in Colab](https://colab.research.google.com/github/alfiedennen/openwakeword-colab-2026/blob/main/train_wakeword.ipynb)

### Cosa sapere prima

- **Il notebook è pensato solo per l'inglese.** Genera gli esempi positivi con Piper e un modello inglese (`en_US-libritts_r-medium.pt`), quindi "ehi uno" uscirebbe con l'accento americano. Non ha un'opzione per cambiare lingua né per caricare WAV propri. Per questo **aggiungiamo a mano i nostri WAV italiani** (i tuoi e quelli delle voci Edge) nelle sue cartelle, dopo che ha generato i suoi.
- **Durata:** con la T4 gratuita circa **2-3 ore** in tutto. Scarica circa 25 GB di dati (impronte ACAV, musica FMA, riverberi MIT), ma li scarica Colab: il tuo disco non c'entra.
- **La sessione può chiudersi** se il tab resta in background a lungo o se sei inattivo. Tieni la scheda aperta e in primo piano, e ogni tanto torna a guardarla.
- **Si esegue una cella alla volta, dall'alto in basso.** Se una cella dà errore, fermati e mandami il messaggio: non saltarla.

### 1. Preparare lo zip (sul PC)

Dalla cartella del progetto:

```powershell
Compress-Archive -Path training_wakeword\positivi_miei, training_wakeword\positivi_tts, training_wakeword\negativi_miei, training_wakeword\negativi_tts, training_wakeword\negativi_conversazioni, training_wakeword\negativi_parlato -DestinationPath training_wakeword\ehi_uno_dati.zip -Force
```

Le ultime due cartelle vengono dai video in `conversazioni/`:

- **`negativi_conversazioni`:** i punti in cui i modelli precedenti scattavano per sbaglio. Sono i negativi più preziosi.
- **`negativi_parlato`:** clip da 3 s di parlato italiano qualsiasi.

Il TG delle 20, I Cesaroni e Crozza restano fuori: servono per misurare il modello nuovo su audio che non ha mai sentito.

Carica `ehi_uno_dati.zip` nella cartella principale ("Il mio Drive") di [Google Drive](https://drive.google.com).

### 2. Aprire il notebook e scegliere la GPU

1. Apri il link [Apri direttamente in Colab](https://colab.research.google.com/github/alfiedennen/openwakeword-colab-2026/blob/main/train_wakeword.ipynb) con lo stesso account Google di Drive.
2. **File → Salva una copia in Drive**: così le tue modifiche restano.
3. **Runtime → Cambia tipo di runtime → T4 GPU** → Salva. Se c'è l'opzione **RAM elevata**, attivala.
4. Se Colab dice che le GPU non sono disponibili, riprova più tardi: di solito la sera e nel weekend sono più occupate.

### 3. Celle 1-9: preparazione

Esegui in ordine le sezioni 1-9 senza cambiare niente. Fanno questo:

| Sezione | Cosa fa | Tempo indicativo |
|---|---|---|
| 1-3 | Installa i programmi e applica alcune correzioni | 5-10 min |
| 4 | Controlla che sia tutto a posto: se dà errore, riesegui le sezioni 1-3 | pochi secondi |
| 5-6 | Scarica i modelli comuni di openWakeWord e i riverberi di stanze vere | pochi minuti |
| 7-8 | Scarica circa 25 GB (impronte ACAV e musica) e converte la musica | 15-40 min |
| 9 | Ritaglia le impronte ACAV a una parte e cancella l'originale | pochi minuti |

**Possono comparire avvisi in giallo (warning) senza conseguenze.** Fermati solo se la cella finisce con un errore in rosso.

### 4. Sezione 10: impostare "ehi uno"

Nella cella di configurazione cambia solo queste righe:

```python
TARGET_PHRASE = ['ehi uno', 'hey uno', 'ei uno']
MODEL_NAME = 'ehi_uno'
```

Nella stessa cella trovi un dizionario di impostazioni. Cambia:

| Voce | Predefinito | Metti | Perché |
|---|---|---|---|
| `n_samples` | 2000 | `500` | Esempi con accento inglese: pochi bastano per la varietà, così prevalgono i nostri italiani (circa 1000 contro 400) |
| `custom_negative_phrases` | `[]` | vedi sotto | Frasi che non devono attivarlo |
| `max_negative_weight` | 1500 | `3000` | "uno" è frequente in italiano e i modelli del 6/12 facevano circa 5 falsi avvii all'ora con la TV: meglio punirli di più |
| `target_false_positives_per_hour` | 0.5 | `0.5` (lascia) | Al massimo un falso avvio ogni 2 ore |

Per `custom_negative_phrases` incolla:

```python
['uno', 'e uno', 'nessuno', 'qualcuno', 'ognuno', 'ehi bruno', 'ehi juno', 'ehi tu', 'hey google', 'rai uno', 'formula uno', 'numero uno']
```

Esegui la cella.

### 5. Sezione 11: esempi sintetici del notebook

Esegui la sezione 11 così com'è: genera gli esempi con la voce inglese. Ci mette un po'.

### 6. Cella da aggiungere: i nostri WAV italiani

**Prima della sezione 12**, aggiungi una cella con il pulsante **+ Codice** e incolla:

```python
from google.colab import drive
drive.mount('/content/drive')
!unzip -q -o /content/drive/MyDrive/ehi_uno_dati.zip -d /content/italiano

import glob, os, random, shutil
random.seed(0)
base = '/content/ehi_uno_output/ehi_uno'
print('Cartelle del notebook:', sorted(os.listdir(base)))   # devono esserci positive_train, positive_test, negative_train, negative_test

def copia(sorgenti, nome, ripeti=1, quota_test=0.15):
    file = [f for s in sorgenti for f in glob.glob(f'/content/italiano/{s}/*.wav')]
    random.shuffle(file)
    n_test = int(len(file) * quota_test)
    for i, f in enumerate(file):
        dest = f'{base}/{nome}_test' if i < n_test else f'{base}/{nome}_train'
        for r in range(ripeti if i >= n_test else 1):
            shutil.copy(f, f'{dest}/it_{r}_{os.path.basename(os.path.dirname(f))}_{os.path.basename(f)}')
    print(nome, len(file), 'file italiani copiati')

copia(['positivi_miei'], 'positive', ripeti=4)   # la tua voce conta di piu': ogni registrazione 4 volte
copia(['positivi_tts'], 'positive')
copia(['negativi_miei', 'negativi_tts'], 'negative')
copia(['negativi_conversazioni'], 'negative', ripeti=3)   # dove i modelli vecchi sbagliavano: contano il triplo
copia(['negativi_parlato'], 'negative')
for d in ('positive_train', 'positive_test', 'negative_train', 'negative_test'):
    print(d, len(os.listdir(f'{base}/{d}')))
```

Eseguila. Colab ti chiede il permesso di accedere a Drive: accetta con il tuo account.

**Controlla l'output:** la prima riga deve elencare `positive_train`, `positive_test`, `negative_train`, `negative_test`. **Se le cartelle hanno nomi diversi o mancano, fermati e mandami l'output**: il percorso delle cartelle l'ho ricavato leggendo il notebook, non l'ho provato.

### 7. Sezioni 12-15: aumento dei dati, addestramento, esportazione

- **12:** porta gli esempi a 16 kHz. I nostri lo sono già.
- **13:** crea le versioni con rumore, musica e riverbero e calcola le impronte. È lunga.
- **14:** addestramento, in tre fasi. Mostra i falsi avvii all'ora (FP/hr) e la percentuale di "ehi uno" riconosciuti. Se i falsi avvii restano alti, il notebook aumenta da solo il peso dei negativi.
- **15:** esporta il modello e lo scarica in automatico nel browser come `ehi_uno.onnx`. Se il download non parte, lo trovi nel pannello file a sinistra in `/content/ehi_uno_output/ehi_uno/ehi_uno.onnx`: clic destro → Scarica.

**Copia anche gli ultimi numeri della sezione 14** (recall e FP/hr) e mandameli insieme al file.

### 8. Dopo

Metti `ehi_uno.onnx` in `uno/audio/models/` e **non toccare ancora `config.py`**. Lo provo con le voci italiane, i tuoi negativi e le frasi con "uno", scelgo la soglia e solo dopo lo collego.

### Problemi frequenti

| Problema | Cosa fare |
|---|---|
| "Cannot connect to GPU backend" | Le GPU gratuite sono finite: riprova più tardi |
| La sessione si è chiusa a metà | Riapri e riesegui dall'inizio. Le sezioni sono ripetibili, ma i file in `/content` si perdono a ogni sessione nuova, quindi i download ripartono |
| Errore alla sezione 4 | Riesegui le sezioni 1-3, poi la 4 |
| Errore di memoria (RAM) | Runtime → Cambia tipo di runtime → attiva RAM elevata, se disponibile, poi ricomincia |
| Riconosce poco la tua voce (recall bassa) | Nella cella da aggiungere metti `ripeti=6` per `positivi_miei`, oppure registra altri esempi e rifai |
| Troppi falsi avvii | `max_negative_weight` a `5000` e rifai dalla sezione 10 |
