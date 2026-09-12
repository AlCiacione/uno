import re

try:
    from num2words import num2words
except ImportError:
    num2words = None

from . import config

# Ordine importante: pattern piu' specifici prima (es. km/h prima di km).
_UNITS_IT = [
    (re.compile(p, re.IGNORECASE), r) for p, r in [
        (r'km/h', 'chilometri orari'), (r'm/s', 'metri al secondo'),
        (r'°C', 'gradi centigradi'), (r'°', 'gradi'),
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

_TAG_RE = re.compile(r'<[^>]+>')
_FRAC_RE = re.compile(r'\\(?:frac|dfrac)\s*\{([^{}]+)\}\s*\{([^{}]+)\}')
_POW_BRACE_RE = re.compile(r'\^\{([^{}]+)\}')
_POW_RE = re.compile(r'\^([A-Za-z0-9]+)')
_LATEX_CMD_RE = re.compile(r'\\[a-zA-Z]+')
_MARKUP_RE = re.compile(r'[*_`~#\[\]\(\)\{\}]')
_APPROX_RE = re.compile(r'\s*≈\s*')
_OPERATOR_RE = re.compile(r'\s*([=+])\s*')
_PERCENT_RE = re.compile(r'(\d+(?:[.,]\d+)?)\s*%')
_FRACTION_SLASH_RE = re.compile(r'(?<=\d)\s*/\s*(?=\d)')
_NUMBER_RE = re.compile(r'\d+(?:[.,]\d+)?')
_SPACES_RE = re.compile(r'\s+')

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
    raw = match.group(0)
    if num2words is None:
        return raw
    normalized = raw.replace('.', '').replace(',', '.') if ',' in raw else raw
    try:
        value = float(normalized)
        if value.is_integer():
            value = int(value)
        return num2words(value, lang='it')
    except (ValueError, NotImplementedError):
        return raw


def clean_text_for_tts(text):
    """Rimuove markdown/tag/LaTeX, espande unita' e numeri, compatta spazi."""
    text = _TAG_RE.sub('', text)
    for pattern, replacement in _MATH_SYMBOLS_IT:
        text = pattern.sub(replacement, text)
    text = _FRAC_RE.sub(r'\1 fratto \2', text)
    text = _POW_BRACE_RE.sub(r' alla \1', text)
    text = _POW_RE.sub(r' alla \1', text)
    text = _LATEX_CMD_RE.sub(' ', text)
    text = text.replace('\\', ' ')
    text = _MARKUP_RE.sub(' ', text)
    text = _APPROX_RE.sub(' circa ', text)
    text = _OPERATOR_RE.sub(r' \1 ', text)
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
    text = _NUMBER_RE.sub(_number_to_words, text)
    return _SPACES_RE.sub(' ', text).strip()


def is_coding_request(text):
    """True se la richiesta e' coding/terminale pesante -> instrada su DeepSeek."""
    return bool(_CODING_RE.search(text))
