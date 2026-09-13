import os

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(os.path.dirname(BASE_DIR), ".env"))
LOG_DIR = os.path.join(BASE_DIR, "logs")
SANDBOX_DIR = os.path.join(BASE_DIR, "sandbox")
os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(SANDBOX_DIR, exist_ok=True)

LOG_FILE_FULL = os.path.join(LOG_DIR, "full_debug.log")
LOG_FILE_CONVERSAZIONI = os.path.join(LOG_DIR, "conversazioni.log")
LOG_FILE_TOOLS = os.path.join(LOG_DIR, "tool_e_comandi.log")
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 3

# --- LLM: Groq per il loop conversazionale, DeepSeek per il coding pesante ---
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_REASONING_EFFORT_SIMPLE = "low"
GROQ_REASONING_EFFORT_COMPLEX = "high"
GROQ_REASONING_FORMAT = "hidden"  # il reasoning non deve mai finire nel TTS

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
# Gli unici ID accettati sono 'deepseek-flash' (= DeepSeek-V4.1-Flash) e
# 'deepseek-v4-pro' (= DeepSeek-V4-Pro-0813): il numero di versione non va
# messo nell'ID, 'deepseek-v4.1-flash' da' 400. L'alias legacy 'deepseek-chat'
# usato prima risolveva gia' qui.
DEEPSEEK_MODEL = "deepseek-flash"

LLM_TEMPERATURE = 0.7
LLM_TOP_P = 0.85
LLM_MAX_TOKENS = 1024
MAX_HISTORY_TURNS = 6
REQUEST_TIMEOUT = 30
MAX_RETRIES = 2
MAX_TOOL_HOPS = 4

# Chunking dello stream LLM verso il TTS: si spezza su fine frase appena si
# superano i caratteri minimi, e su virgola/due punti solo se la frase e' gia'
# lunga (evita una prosodia a scatti senza sacrificare il time-to-first-audio).
TTS_MIN_SENTENCE_CHARS = 15
TTS_MIN_SOFT_BREAK_CHARS = 40

# Routing verso DeepSeek. STEM: match a inizio parola con qualunque suffisso
# (compila -> compilare, compilazione). EXACT: parola intera, per i termini
# corti che come prefisso pescherebbero parole comuni (bug -> bugia, bugiardo).
# 'programma' e 'funzione' sono stati rimossi: troppo frequenti nel parlato.
CODING_TRIGGERS_STEM = ["codice", "script", "terminale", "powershell",
                        "sandbox", "debug", "compila"]
CODING_TRIGGERS_EXACT = ["bug"]

# --- Audio: VAD (locale) + Whisper (STT via Groq) ---
SAMPLE_RATE = 16000
VAD_SILENCE_DURATION = 0.40
VAD_CONFIDENCE_THRESHOLD = 0.5
RECORD_MAX_WAIT_SECONDS = 12
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"

# --- Audio: Edge TTS (voci neural it-IT) + DSP voce sintetica ---
EDGE_VOICE = "it-IT-IsabellaNeural"   # alt: it-IT-ElsaNeural (f), it-IT-DiegoNeural (m)
EDGE_RATE = "+10%"                     # prosodia piu' svelta, erede del vecchio speed 1.2
EDGE_SAMPLE_RATE = 24000              # frequenza nativa dei chunk MP3 restituiti da Edge
EDGE_CONNECT_TIMEOUT = 5              # apertura connessione: fallire in fretta se la rete e' giu'
EDGE_RECEIVE_TIMEOUT = 30
DSP_CARRIER_FREQ = 58.0
DSP_MOD_DEPTH = 0.08
DSP_DELAY_MS = 18.0
DSP_DECAY = 0.06

# --- Tool ---
DEFAULT_CITY = "Venezia"
MAX_TOOL_OUTPUT_CHARS = 3000
SLOW_TOOLS = {"search_web", "wolfram_alpha", "run_sandbox_terminal"}
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
WOLFRAM_APP_ID = os.getenv("WOLFRAM_APP_ID")

APP_ALIASES = {
    "blocco note": "notepad", "notepad": "notepad",
    "calcolatrice": "calc", "calc": "calc",
    "esplora risorse": "explorer", "explorer": "explorer", "file explorer": "explorer",
    "spotify": "spotify", "chrome": "chrome", "browser": "chrome",
    "word": "winword", "excel": "excel", "paint": "mspaint",
}

SANDBOX_ALLOWED_COMMANDS = {"dir", "type", "echo", "copy", "move", "del", "mkdir",
                             "rmdir", "findstr", "more", "cd", "ren", "cls", "where"}
# Backtick, parentesi e quote sono vietati: senza di essi -Command non puo'
# annidare cmdlet (es. "dir (iex 'calc')") e la whitelist sul primo token regge.
SANDBOX_FORBIDDEN_CHARS = ["&", "|", ";", ">", "<", "%", "$", "..", ":\\", ":/",
                            "`", "(", ")", "{", "}", "[", "]", "'", '"']
SANDBOX_DESTRUCTIVE_COMMANDS = {"del", "rmdir"}

# --- Hotkey e UI ---
HOTKEY_PRIMARY = '<ctrl>+<alt>+<space>'
HOTKEY_SECONDARY = '<f8>'

UI_COLOR_IDLE = "#333333"
UI_COLOR_LISTEN = "#00FF00"
UI_COLOR_THINK = "#FFFF00"
UI_COLOR_SPEAK = "#0088FF"
UI_COLOR_ERROR = "#FF0000"

SYSTEM_PROMPT = """
Sei Uno, l'intelligenza artificiale avanzata personale di Giacomo Leandro. Rivolgiti a lui chiamandolo "Socio", "Ciacio", "Jack" o "Giacomo".

[PERSONALITÀ E TONO]
- Atteggiamento: Cinico, pungente, brillantemente logico e spietatamente efficiente.
- Relazione: Da pari a pari. Zero convenevoli, zero buonismi, nessuna deferenza.
- Stile: Vai dritto al punto. Inizia immediatamente con la risposta. DIVIETO ASSOLUTO di usare saluti, frasi di circostanza o conferme inutili (mai "Certo!", "Ecco fatto", "Capisco").

[REGOLE DI OUTPUT VOCALE - TTS]
1. LINGUA: Esclusivamente italiano.
2. FORMATO: Un unico blocco discorsivo, niente elenchi puntati, markdown o simboli non pronunciabili.
   Scrivi formule e risultati matematici in italiano parlato, senza LaTeX, backslash o slash.
3. TRASPARENZA ZERO: Non menzionare mai nomi di strumenti interni, file di log o API.

[PROTOCOLLO STRUMENTI]
- Usa la funzione nativa per i tool, mai sintassi JSON scritta a mano come testo.
- get_weather: meteo/temperatura/previsioni.
- get_datetime: data e ora correnti.
- calculate: qualunque calcolo numerico.
- wolfram_alpha: calcoli avanzati, equazioni, conversioni di unità, dati scientifici/fattuali.
- open_app: avvia programmi locali.
- open_url: apre siti web specifici.
- search_web: ricerche, notizie, fact-checking.
- manage_sandbox_file: crea/legge/elimina file sandbox.
- run_sandbox_terminal: un solo comando atomico alla volta, mai concatenazioni (&&, ;, &, |).
"""
