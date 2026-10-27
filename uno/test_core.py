"""Self-check offline: `python -m uno.test_core` dalla root del progetto."""
import re

from uno import config
from uno.llm.history import ConversationManager
from uno.text_processing import clean_text_for_tts as tts, split_ready


def _stream(tokens):
    """Simula _stream_and_speak: chunk pronti durante lo stream + resto finale."""
    out, buf, first = [], "", True
    for tok in tokens:
        buf += tok
        while True:
            ready, buf = split_ready(buf, first)
            if ready is None:
                break
            out.append(ready)
            first = False
    if buf.strip():
        out.append(buf)
    return out


def _words(text):
    return re.findall(r'\S+\s*', text)


def _numbers():
    assert tts('Costa 1.000 euro, anzi 2.500.') == 'Costa mille euro, anzi duemilacinquecento.'
    assert tts('Sono 1.234.567 celle.') == (
        'Sono un milione e duecentotrentaquattromilacinquecentosessantasette celle.')
    assert tts('1.234,5') == 'milleduecentotrentaquattro virgola cinque'
    assert tts('Pi greco vale 3,14.') == 'Pi greco vale tre virgola quattordici.'
    assert tts('20.9') == 'venti virgola nove'
    assert tts('3.14159') == 'tre virgola uno quattro uno cinque nove'
    assert tts('3,14159') == 'tre virgola uno quattro uno cinque nove'
    assert tts('0,05') == 'zero virgola zero cinque'
    assert tts('25.0') == 'venticinque'
    assert tts('fa -5 gradi') == 'fa meno cinque gradi'
    assert tts('(-3)') == 'meno tre'
    assert tts('da 5-10 a sud-est') == 'da cinque-dieci a sud-est'
    assert tts('x = 2 + 3') == 'x uguale due più tre'
    assert tts('sud‑est, nord‐ovest, 5–2') == 'sud-est, nord-ovest, cinque-due'
    assert tts('12,5%') == 'dodici virgola cinque percento'
    assert tts('Il 12/09/2025 alle 19:45') == (
        'Il dodici settembre duemilaventicinque alle diciannove e quarantacinque')
    assert tts('20°C, 15 km/h, 3 m/s, 1/2') == (
        'venti gradi centigradi, quindici chilometri orari, tre metri al secondo, uno fratto due')
    # Rete di sicurezza LaTeX: se il modello scivola, niente dangling "R alla" o
    # simboli impronunciabili; greche a parole, indici/pedici detti a voce.
    assert tts(r'\(R_{ij}=R^{k}{}_{ikj}\)') == 'R ij uguale R alla k ikj'
    assert tts(r'g_{\mu\nu}') == 'g mu nu'
    assert tts(r'\nabla_\alpha V^\beta') == 'nabla alfa V alla beta'
    assert 'alla su' not in tts(r'\(R^{\mu}{}_{\nu}\) su \(\mu\)')  # niente esponente orfano
    # Artefatti di gpt-oss: note tra quadre sparite, frasi attaccate separate.
    assert tts('Indica la partenza.Dove ti trovi?[awaiting user]') == 'Indica la partenza. Dove ti trovi?'
    assert tts('Costa 3.50 euro.') == 'Costa tre virgola cinquanta euro.'  # i decimali non si toccano


def _chunker():
    # Punteggiatura non ancora seguita da spazio: 2.300 e 3,14 non si spezzano.
    tokens = ['Il numero di Reynolds critico vale circa 2', '.', '300', ' nel tubo.']
    assert _stream(tokens) == [''.join(tokens)]
    tokens = ['La pressione nel condotto principale scende a 3', ',', '14 bar', ' quindi ok.']
    assert _stream(tokens) == [''.join(tokens)]

    # Primo chunk: frase breve completa -> subito.
    assert split_ready('Sono le 19:45, Socio. Se lanci', True) == ('Sono le 19:45, Socio.', 'Se lanci')
    assert split_ready('Sì. Poi', True) == (None, 'Sì. Poi')

    # Frase lunga: taglio su virgola solo oltre TTS_FIRST_SOFT_BREAK_CHARS.
    first = ("Allora, la portata dipende dal diametro interno, dalla viscosità cinematica "
             "del fluido, dalla rugosità relativa della parete e dalla velocità media, ")
    later = ("quindi serve Reynolds. Sì. No. Forse. Poi vediamo i dati, con calma. "
             "Il resto dopo cena, promesso. Fine.")
    out = _stream(_words(first + later))
    assert out[0].endswith(',') and len(out[0]) >= config.TTS_FIRST_SOFT_BREAK_CHARS
    assert len(out) >= 3, out
    # Dopo il primo: solo fine frase, frasi brevi unite fino a TTS_MIN_CHUNK_CHARS.
    for chunk in out[1:-1]:
        assert chunk[-1] in '.!?…' and len(chunk.strip()) >= config.TTS_MIN_CHUNK_CHARS, chunk
    assert all(not c.rstrip().endswith((',', ';', ':')) for c in out[1:])
    assert ' '.join(c.strip() for c in out) == (first + later).strip()


def _history():
    h = ConversationManager("sys")
    for t in range(6):
        h.add_user(f"domanda {t}")
        calls = [{"id": f"c{t}_{i}", "type": "function",
                  "function": {"name": "x", "arguments": "{}"}} for i in range(2)]
        h.add_assistant("", calls)
        for c in calls:
            h.add_tool_result("r", c["id"])
        h.add_assistant(f"risposta {t}")
    h.compact_tool_results()
    h.trim()
    msgs = h.messages
    assert len(msgs) < 31  # trim ha tagliato (e il taglio ingenuo cadeva su un 'tool')
    assert msgs[0]["role"] == "system" and msgs[1]["role"] == "user"
    seen = set()
    for m in msgs:
        seen |= {tc["id"] for tc in m.get("tool_calls", [])}
        if m["role"] == "tool":
            assert m["tool_call_id"] in seen, m


def demo():
    _numbers()
    _chunker()
    _history()
    print("ok")


if __name__ == "__main__":
    demo()
