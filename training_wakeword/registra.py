"""Registra la tua voce, una frase alla volta, in WAV 16 kHz mono. L'audio resta sul PC.

Uso (dalla cartella del progetto):
    uv run --no-sync python training_wakeword/registra.py positivi    -> "ehi uno" e varianti
    uv run --no-sync python training_wakeword/registra.py negativi    -> frasi simili che NON devono attivarlo

Premi Invio, parla entro 2,5 secondi, ripeti. Scrivi 'q' e Invio per finire.
Chiudi UNO prima di registrare (usa lo stesso microfono).
"""
import os
import sys
import wave

import sounddevice as sd

QUI = os.path.dirname(os.path.abspath(__file__))
DURATA = 2.5
SUGGERIMENTI = {
    "positivi": ["normale, vicino al microfono", "a 2-3 metri", "a bassa voce", "di fretta", "stanco/strascicato",
                 "con la TV o la musica accese", "dall'altra parte della stanza", "ridendo", "'ei uno' senza h",
                 "'ehi Uno!' chiamandolo forte"],
    "negativi": [r.strip() for r in open(os.path.join(QUI, "frasi_negative.txt"), encoding="utf-8") if r.strip()],
}


def main():
    tipo = sys.argv[1] if len(sys.argv) > 1 else "positivi"
    out = os.path.join(QUI, f"{tipo}_miei")
    os.makedirs(out, exist_ok=True)
    n = len(os.listdir(out))
    sugg = SUGGERIMENTI[tipo]
    print(f"Salvo in {out}. Gia' presenti: {n}.")
    while True:
        s = sugg[n % len(sugg)]
        cmd = input(f"[{n + 1}] {'Di: ehi uno' if tipo == 'positivi' else 'Di'} ({s}) - Invio per registrare, q per uscire: ")
        if cmd.strip().lower() == "q":
            break
        audio = sd.rec(int(DURATA * 16000), samplerate=16000, channels=1, dtype="int16")
        sd.wait()
        with wave.open(os.path.join(out, f"{tipo}_{n:04d}.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(audio.tobytes())
        n += 1
    print(f"Totale: {n} registrazioni.")


if __name__ == "__main__":
    main()
