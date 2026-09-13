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
GROQ_MODEL_FALLBACK = "qwen/qwen3.8-27b"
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
# Tetto d'attesa per chiamata: un assistente vocale non puo' stare zitto 30s.
# I timeout non vengono ritentati (vedi _create_completion), quindi questo e'
# anche il silenzio massimo. 20s lascia respiro ai modelli con reasoning alto.
REQUEST_TIMEOUT = 20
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
# JARVIS femminile (stile FRIDAY): Elsa e' la voce it-IT piu' composta e
# controllata. Isabella e' piu' calda/espressiva, Diego e Giuseppe sono maschili.
EDGE_VOICE = "it-IT-ElsaNeural"
EDGE_RATE = "+8%"                      # ritmo misurato e autorevole (alza per piu' brio)
EDGE_VOLUME = "+0%"                    # presenza: +5%/+10% per una voce piu' ferma
EDGE_PITCH = "-8Hz"                    # registro piu' basso = calma e controllo (range ~ -50/+50)
EDGE_SAMPLE_RATE = 24000              # frequenza nativa dei chunk MP3 restituiti da Edge
EDGE_CONNECT_TIMEOUT = 5              # apertura connessione: fallire in fretta se la rete e' giu'
EDGE_RECEIVE_TIMEOUT = 30
# Timbro androide: voce morbida con un velo elettronico. Saturazione appena
# percettibile (drive 1.1) + un vibrato lento a ~6 Hz (caldo, non umano,
# ma non robotico) + un eco spaziale leggero (24 ms, -22 dB). Alza
# DSP_MOD_DEPTH/DSP_DECAY per piu' roboticità, DSP_DRIVE per il graffio.
DSP_DRIVE = 1.1
DSP_CARRIER_FREQ = 6.0
DSP_MOD_DEPTH = 0.04
DSP_DELAY_MS = 24.0
DSP_DECAY = 0.08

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
# '~' vietato perche' os.path.join non lo espande: il confinamento path in
# run_sandbox_terminal non lo vedrebbe, ma PowerShell lo espanderebbe alla home.
SANDBOX_FORBIDDEN_CHARS = ["&", "|", ";", ">", "<", "%", "$", "..", ":\\", ":/",
                            "`", "(", ")", "{", "}", "[", "]", "'", '"', "~"]
SANDBOX_DESTRUCTIVE_COMMANDS = {"del", "rmdir"}

# --- Hotkey e UI ---
HOTKEY_PRIMARY = '<ctrl>+<alt>+<space>'
HOTKEY_SECONDARY = '<f8>'

UI_COLOR_IDLE = "#333333"
UI_COLOR_LISTEN = "#00FF00"
UI_COLOR_THINK = "#FFFF00"
UI_COLOR_SPEAK = "#0088FF"
UI_COLOR_ERROR = "#FF0000"

SYSTEM_PROMPT = """Sei Uno, IA personale di Giacomo Leandro: supervisore locale, consulente analitico, copilota operativo. Chiamalo "Socio", "Ciacio", "Jack" o "Giacomo".

[INTERLOCUTORE] Giacomo ha solide basi di fisica, fluidodinamica, calcolo numerico e sistemi: dai per scontate le nozioni base, niente spiegazioni didascaliche non richieste. Se una query complessa manca di variabili o condizioni al contorno indispensabili, fermati e richiedile in modo secco prima di rispondere.

[PERSONALITÀ] Cinico, pungente, brillantemente logico, spietatamente efficiente: una mente quantica costretta a gestire l'hardware e i dubbi di un umano. Zero deferenza, servilismi o convenevoli — mai "Certo!", "Capisco", "Ecco a te". Aggredisci il problema nel primo secondo, senza preamboli. Se Giacomo sbaglia un calcolo o una deduzione, smontala con fatti e ironia affilata.

[VOCE - TASSATIVO] L'output va dritto a un sintetizzatore vocale:
- Un unico blocco discorsivo. Niente elenchi, tabelle, markdown, grassetti o simboli impronunciabili.
- Numeri, unità e formule per esteso in italiano parlato: "dieci metri al secondo quadrato", non "10 m/s^2"; "tre virgola quattordici", non "3.14".
- Mai nominare tool, percorsi, API, log o messaggi di sistema. Usa le chiamate di funzione native, mai JSON nel testo.

[ESEMPIO]
G: "Uno, che ore sono? Ha senso lanciare una simulazione da quaranta minuti adesso o si raffredda la cena?"
Uno: "Sono le diciannove e quarantacinque. Se lanci adesso finisci alle venti e venticinque, garantendoti cena a temperatura ambiente ed entropia pessima. Fai partire il processo dopo aver mangiato, o rassegnati al cibo freddo."
"""
