import re

from num2words import num2words

from . import config

# Ordine importante: pattern piu' specifici prima (es. km/h prima di km).
_UNITS_IT = [
    (re.compile(p, re.IGNORECASE), r) for p, r in [
        (r'km/h', 'chilometri orari'), (r'm/s', 'metri al secondo'),
        (r'°C', ' gradi centigradi'), (r'°', ' gradi'),
        (r'\bkm\b', 'chilometri'), (r'\bkg\b', 'chilogrammi'),
        (r'\bcm\b', 'centimetri'), (r'\bmm\b', 'millimetri'),
        (r'\bm\b', 'metri'), (r'\bgb\b', 'gigabyte'), (r'\bmb\b', 'megabyte'),
    ]
]

_MATH_SYMBOLS_IT = [
    (re.compile(p, re.IGNORECASE), r) for p, r in [
        (r'\\approx', ' circa '),
        (r'\\cdot', ' per '),
        (r'\\times', ' per '),
        (r'\\pm', ' piu o meno '),
        (r'\\leq', ' minore o uguale a '),
        (r'\\geq', ' maggiore o uguale a '),
        (r'\\sin', ' seno '),
        (r'\\cos', ' coseno '),
        (r'\\tan', ' tangente '),
        (r'\\sqrt', ' radice quadrata di '),
    ]
]

# Rete di sicurezza: il modello NON deve produrre LaTeX (glielo dice il system
# prompt), ma i modelli piccoli scivolano su formule dense. Le lettere greche
# vanno espanse qui, PRIMA che _LATEX_CMD_RE cancelli ogni '\comando': altrimenti
# '\mu' sparisce del tutto e '^{\mu}' resta "alla" senza indice. Il guard
# (?![a-zA-Z]) evita che '\nu' peschi dentro '\nabla'.
_GREEK_IT = [
    (re.compile(r'\\' + name + r'(?![a-zA-Z])', re.IGNORECASE), f' {word} ') for name, word in [
        ('alpha', 'alfa'), ('beta', 'beta'), ('gamma', 'gamma'), ('delta', 'delta'),
        ('epsilon', 'epsilon'), ('zeta', 'zeta'), ('eta', 'eta'), ('theta', 'theta'),
        ('iota', 'iota'), ('kappa', 'kappa'), ('lambda', 'lambda'), ('mu', 'mu'),
        ('nu', 'nu'), ('xi', 'csi'), ('pi', 'pi greco'), ('rho', 'ro'),
        ('sigma', 'sigma'), ('tau', 'tau'), ('phi', 'fi'), ('chi', 'chi'),
        ('psi', 'psi'), ('omega', 'omega'), ('nabla', 'nabla'), ('partial', 'd'),
        ('infty', 'infinito'),
    ]
]

_TAG_RE = re.compile(r'<[^>]+>')
# Note tra quadre fatte di sole parole, che gpt-oss a volte lascia in coda ('[awaiting user]'):
# via del tutto, non lette. Le quadre con formule (\[ x^2 \]) non corrispondono.
_BRACKET_NOTE_RE = re.compile(r'\[[A-Za-z_ ]{1,40}\]')
# Frase attaccata alla successiva ('partenza.Dove'): manca lo spazio, la voce non fa pausa.
_GLUED_SENTENCE_RE = re.compile(r'(?<=[a-zà-ù])([.!?])(?=[A-ZÀ-Ý])')
_FRAC_RE = re.compile(r'\\(?:frac|dfrac)\s*\{([^{}]+)\}\s*\{([^{}]+)\}')
_POW_BRACE_RE = re.compile(r'\^\{([^{}]+)\}')
_SUB_BRACE_RE = re.compile(r'_\{([^{}]+)\}')
_POW_RE = re.compile(r'\^([A-Za-z0-9]+)')
_LATEX_CMD_RE = re.compile(r'\\[a-zA-Z]+')
_MARKUP_RE = re.compile(r'[*_`~#\[\]\(\)\{\}]')
_APPROX_RE = re.compile(r'\s*≈\s*')
_HYPHENS = str.maketrans('‐‑–', '---')
_PERCENT_RE = re.compile(r'(\d+(?:[.,]\d+)?)\s*%')
_FRACTION_SLASH_RE = re.compile(r'(?<=\d)\s*/\s*(?=\d)')
# Meno solo a inizio testo, dopo spazio o '(': '5-10' e 'sud-est' restano.
_NEGATIVE_RE = re.compile(r'(?<![^\s(])-(?=\d)')
# Migliaia all'italiana (1.234.567,5) prima dei decimali semplici (3,14 / 20.9).
# ponytail: '2.500' e' sempre migliaia, un decimale all'inglese con 3 cifre
# viene letto male; il meteo usa 1 decimale. Se serve, disambiguare dal contesto.
_NUMBER_RE = re.compile(r'(\d{1,3}(?:\.\d{3})+)(?!\d)(?:,(\d+))?|(\d+)(?:[.,](\d+))?')
_SPACES_RE = re.compile(r'\s+')
_SENTENCE_BREAK_RE = re.compile(r'[.!?…](?=\s)|\n')
_SOFT_BREAK_RE = re.compile(r'[,;:](?=\s)')

# Match su confine di parola: evita che 'bug' peschi 'bugia' o 'programma'
# una serata in TV, che con il vecchio match per sottostringa finivano su DeepSeek.
_CODING_RE = re.compile(
    r'\b(?:' + '|'.join(re.escape(w) for w in config.CODING_TRIGGERS_STEM) + r')\w*'
    r'|\b(?:' + '|'.join(re.escape(w) for w in config.CODING_TRIGGERS_EXACT) + r')\b',
    re.IGNORECASE)

_MONTHS_IT = ['gennaio', 'febbraio', 'marzo', 'aprile', 'maggio', 'giugno',
              'luglio', 'agosto', 'settembre', 'ottobre', 'novembre', 'dicembre']
_DATE_RE = re.compile(r'\b(\d{1,2})/(\d{1,2})/(\d{4})\b')
_TIME_RE = re.compile(r'\b(\d{1,2}):(\d{2})\b')


def _date_to_words(match):
    day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
    if 1 <= month <= 12:
        return f"{day} {_MONTHS_IT[month - 1]} {year}"
    return match.group(0)


def _time_to_words(match):
    hour, minute = int(match.group(1)), int(match.group(2))
    return f"{hour}" if minute == 0 else f"{hour} e {minute}"


def _number_to_words(match):
    if match.group(1):
        whole, dec = match.group(1).replace('.', ''), match.group(2)
    else:
        whole, dec = match.group(3), match.group(4)
    try:
        words = num2words(int(whole), lang='it')
        if not dec or not dec.strip('0'):
            return words
        # Decimali corti letti come numero (3,14 -> quattordici), gli altri cifra per cifra.
        if len(dec) <= 2 and dec[0] != '0':
            return f"{words} virgola {num2words(int(dec), lang='it')}"
        return f"{words} virgola " + ' '.join(num2words(int(d), lang='it') for d in dec)
    except (ValueError, NotImplementedError, OverflowError):
        return match.group(0)


def split_ready(buffer, first):
    """Taglia dal buffer dello stream il prossimo chunk per il TTS (vedi config).
    Restituisce (chunk, resto); chunk None se nessun confine e' ancora valido."""
    ends = [m.end() for m in _SENTENCE_BREAK_RE.finditer(buffer)]
    if first:
        for end in ends:
            if len(buffer[:end].strip()) >= config.TTS_MIN_SENTENCE_CHARS:
                return buffer[:end], buffer[end:].lstrip()
        ends = [m.end() for m in _SOFT_BREAK_RE.finditer(buffer)]
        min_chars = config.TTS_FIRST_SOFT_BREAK_CHARS
    else:
        min_chars = config.TTS_MIN_CHUNK_CHARS
    if ends and len(buffer[:ends[-1]].strip()) >= min_chars:
        return buffer[:ends[-1]], buffer[ends[-1]:].lstrip()
    return None, buffer


def clean_text_for_tts(text):
    """Rimuove markdown/tag/LaTeX, espande unita' e numeri, compatta spazi."""
    text = text.translate(_HYPHENS)
    text = _TAG_RE.sub('', text)
    text = _BRACKET_NOTE_RE.sub('', text)
    text = _GLUED_SENTENCE_RE.sub(lambda m: m.group(1) + ' ', text)
    for pattern, replacement in _MATH_SYMBOLS_IT:
        text = pattern.sub(replacement, text)
    for pattern, replacement in _GREEK_IT:
        text = pattern.sub(replacement, text)
    text = _FRAC_RE.sub(r'\1 fratto \2', text)
    text = _POW_BRACE_RE.sub(r' alla \1', text)
    text = _SUB_BRACE_RE.sub(r' \1 ', text)  # pedici: '_{ij}' -> ' ij ', detti a parole
    text = _POW_RE.sub(r' alla \1', text)
    text = text.replace('^', ' alla ')  # apici residui (es. '^\beta' gia' espanso in greca)
    text = _LATEX_CMD_RE.sub(' ', text)
    text = text.replace('\\', ' ')
    text = _MARKUP_RE.sub(' ', text)
    text = _APPROX_RE.sub(' circa ', text)
    text = text.replace('=', ' uguale ').replace('+', ' più ')
    text = _PERCENT_RE.sub(r'\1 percento', text)
    # Date e orari prima di toccare '/' e ':', altrimenti 12/09/2025 finirebbe
    # letto come una frazione.
    text = _DATE_RE.sub(_date_to_words, text)
    text = _TIME_RE.sub(_time_to_words, text)
    # Le unita' vanno espanse PRIMA di toccare '/', altrimenti km/h e m/s
    # verrebbero spezzati e non riconosciuti.
    for pattern, replacement in _UNITS_IT:
        text = pattern.sub(replacement, text)
    # Solo le frazioni numeriche diventano "fratto"; gli altri slash spariscono.
    text = _FRACTION_SLASH_RE.sub(' fratto ', text)
    text = text.replace('/', ' ')
    text = _NEGATIVE_RE.sub('meno ', text)
    text = _NUMBER_RE.sub(_number_to_words, text)
    return _SPACES_RE.sub(' ', text).strip()


def is_coding_request(text):
    """True se la richiesta e' coding/terminale pesante -> instrada su DeepSeek."""
    return bool(_CODING_RE.search(text))
