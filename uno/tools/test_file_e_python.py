"""Self-check dei tool 'file', 'python' e 'conferma' su cartelle temporanee
(i file veri non si toccano). Gli script Python passano da uv: serve la rete
la prima volta, poi la cache.

`python -m uno.tools.test_file_e_python` dalla root del progetto.
"""
import logging
import os
import tempfile
from unittest import mock

logging.disable(logging.CRITICAL)  # ponytail: niente righe di test nei log reali

from uno import config
from uno.core import state
from uno.tools import file_e_python as fp


def _risponde(testo):
    """Simula un nuovo messaggio di Giacomo (come fa query_llm_stream)."""
    state.turno_utente += 1
    state.testo_utente = testo


def demo():
    base = tempfile.mkdtemp()  # sotto la cartella utente (AppData\Local\Temp)
    sandbox, fuori, cestino = (os.path.join(base, n) for n in ("sandbox", "fuori", "cestino"))
    for d in (sandbox, fuori):
        os.makedirs(d)
    with mock.patch.object(fp, "SANDBOX", os.path.realpath(sandbox)), \
         mock.patch.object(config, "DA_ELIMINARE_DIR", cestino), \
         mock.patch.object(fp.os, "startfile", lambda p: None, create=True):
        # Percorsi: fuori dalla cartella utente mai, relativi = sandbox.
        assert fp.file("leggi", r"C:\Windows\win.ini").startswith("Errore file")
        assert fp._risolvi("a/b.txt") == (os.path.join(os.path.realpath(sandbox), "a", "b.txt"), True)

        # Sandbox: tutto libero, senza conferme.
        assert fp.file("scrivi", "note/a.txt", contenuto="ciao").startswith("Scritto")
        assert fp.file("aggiungi", "note/a.txt", contenuto=" mondo").startswith("Scritto")
        assert fp.file("leggi", "note/a.txt") == "ciao mondo"
        assert "note/" in fp.file("elenca")
        assert "a.txt" in fp.file("cerca", "", testo="A.TX")
        assert fp.file("copia", "note/a.txt", "b.txt").startswith("Copiato")
        assert fp.file("elimina", "b.txt").startswith("Eliminato")
        assert not os.path.exists(os.path.join(sandbox, "b.txt"))

        # Fuori: aprire chiede conferma; prima della risposta 'conferma' non esegue.
        f = os.path.join(fuori, "dati.txt")
        with open(f, "w", encoding="utf-8") as h:
            h.write("segreto")
        assert fp.file("leggi", f).startswith("IN ATTESA DI CONFERMA")
        assert "non ha ancora risposto" in fp.conferma()      # il modello non puo' confermare da solo
        _risponde("no, lascia stare")
        assert "non ha confermato" in fp.conferma()
        assert fp.conferma().startswith("Nessuna operazione")  # annullata, non resta in sospeso
        fp.file("leggi", f)
        _risponde("Sì, vai.")
        assert fp.conferma() == "segreto"

        # Fuori non si elimina mai: si sposta nel cestino da verificare.
        assert fp.file("elimina", f).startswith("IN ATTESA")
        _risponde("ok")
        assert "DA ELIMINARE" in fp.conferma()
        assert not os.path.exists(f) and len(os.listdir(cestino)) == 1

        # Python: libero in sandbox, grafici, librerie solo con nomi validi.
        assert fp.python("print(6 * 7)").strip() == "42"
        grafico = "import matplotlib.pyplot as plt\nplt.plot([1, 2, 3])\nplt.savefig('g.png')"
        assert "Aperti sul PC: g.png" in fp.python(grafico)
        assert fp.python("print(1)", librerie=["numpy; rm -rf"]).startswith("Errore")
        # Scrivere fuori: conferma, poi riesecuzione col percorso consentito.
        g = os.path.join(fuori, "out.txt").replace("\\", "/")
        assert fp.python(f"open('{g}', 'w').write('x')").startswith("IN ATTESA")
        _risponde("sì")
        fp.conferma()
        assert os.path.exists(g)
        # Eliminare fuori e lanciare programmi: vietato anche con conferma.
        assert fp.python(f"import os; os.remove('{g}')").startswith("Vietato")
        assert os.path.exists(g)
        assert fp.python("import subprocess; subprocess.run(['cmd', '/c', 'echo'])").startswith("Vietato")
    print("ok")


if __name__ == "__main__":
    demo()
