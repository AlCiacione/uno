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

2. **Comprimi le quattro cartelle** `positivi_tts`, `negativi_tts`, `positivi_miei`, `negativi_miei` in uno zip e caricalo su Google Drive.

3. **Su Colab:** apri il notebook, scegli una GPU (Runtime → Cambia tipo di runtime) e monta Drive.
   - Parola: `ehi uno`.
   - Come esempi positivi aggiungi i tuoi WAV e quelli delle voci Edge.
   - Se il notebook genera anche lui la voce con Piper, sostituisci la voce inglese con una italiana (`it_IT-paola-medium`).
   - Aggiungi i negativi italiani a quelli già calcolati che il notebook scarica.
   - Avvia con i valori predefiniti.

4. **Esporta** `ehi_uno.onnx` e mettilo in `uno/audio/models/`.

5. **Non cambiare ancora `config.py`.** Passami il file: lo provo con voci italiane e frasi con "uno", scelgo la soglia e solo dopo lo collego.

## Se i risultati non vanno

- **Si attiva da solo:** aggiungi negativi tuoi e registrazioni di TV o podcast in italiano, poi riaddestra dando più peso ai negativi.
- **Non ti sente:** aggiungi registrazioni tue in condizioni diverse (distanza, rumore, stanchezza).
