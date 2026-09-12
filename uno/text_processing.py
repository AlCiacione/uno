import re

try:
    from num2words import num2words
except ImportError:
    num2words = None

from . import config

# Ordine importante: pattern piu' specifici prima (es. km/h prima di km).
_UNITS_IT = [
    (r'km/h', 'chilometri orari'), (r'm/s', 'metri al secondo'),
    (r'°C', 'gradi centigradi'), (r'°', 'gradi'),
    (r'\bkm\b', 'chilometri'), (r'\bkg\b', 'chilogrammi'),
    (r'\bcm\b', 'centimetri'), (r'\bmm\b', 'millimetri'),
    (r'\bm\b', 'metri'), (r'\bgb\b', 'gigabyte'), (r'\bmb\b', 'megabyte'),
]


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
    """Rimuove markdown/tag, espande unita' e numeri, compatta spazi."""
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'[*_`~#\[\]\(\)]', '', text)
    text = re.sub(r'(\d+(?:[.,]\d+)?)\s*%', r'\1 percento', text)
    for pattern, replacement in _UNITS_IT:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    text = re.sub(r'\d+(?:[.,]\d+)?', _number_to_words, text)
    return re.sub(r'\s+', ' ', text).strip()


def is_coding_request(text):
    """True se la richiesta e' coding/terminale pesante -> instrada su DeepSeek."""
    t = text.lower()
    return any(word in t for word in config.CODING_TRIGGERS)
