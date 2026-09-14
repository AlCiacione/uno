"""Configurazione centrale di UNO: percorsi, chiavi API, parametri di LLM/audio/TTS/UI e il system prompt."""
import os

from dotenv import load_dotenv

# --- Percorsi e log ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(os.path.dirname(BASE_DIR), ".env"))
LOG_DIR = os.path.join(BASE_DIR, "logs")
SANDBOX_DIR = os.path.join(BASE_DIR, "sandbox")
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(SANDBOX_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)

LOG_FILE_FULL = os.path.join(LOG_DIR, "full_debug.log")               # log di debug completo (tutti i canali)
LOG_FILE_CONVERSAZIONI = os.path.join(LOG_DIR, "conversazioni.log")   # solo turni utente/assistente
LOG_FILE_TOOLS = os.path.join(LOG_DIR, "tool_e_comandi.log")          # solo chiamate a tool/comandi
LOG_MAX_BYTES = 5 * 1024 * 1024       # dimensione massima di un file di log prima della rotazione
LOG_BACKUP_COUNT = 3                  # quanti file ruotati tenere in archivio

# --- LLM: Groq per il loop conversazionale, DeepSeek per il coding pesante ---
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_MODEL_FALLBACK = "qwen/qwen3.8-27b"   # usato se GROQ_MODEL non risponde
GROQ_REASONING_EFFORT_SIMPLE = "low"       # sforzo di ragionamento per richieste semplici
GROQ_REASONING_EFFORT_COMPLEX = "high"     # sforzo di ragionamento per richieste complesse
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
MAX_HISTORY_TURNS = 6                 # quanti turni di conversazione tenere in memoria
# Tetto d'attesa per chiamata: un assistente vocale non puo' stare zitto 30s.
# I timeout non vengono ritentati (vedi _create_completion), quindi questo e'
# anche il silenzio massimo. 20s lascia respiro ai modelli con reasoning alto.
REQUEST_TIMEOUT = 20
MAX_RETRIES = 2                       # tentativi per errori non di timeout (rete, 5xx, ecc.)
MAX_TOOL_HOPS = 4                     # massimo di round trip tool-calling in una singola risposta

# Chunking dello stream LLM verso il TTS. Edge sintetizza ogni chunk da solo e
# ne chiude l'intonazione: ogni taglio suona come un punto. Quindi:
# - il PRIMO chunk si chiude a fine frase (>= TTS_MIN_SENTENCE_CHARS) oppure, se
#   la frase e' lunga, su virgola/due punti (>= TTS_FIRST_SOFT_BREAK_CHARS): serve
#   solo ad anticipare il primo audio;
# - i successivi solo a fine frase, unendo le frasi brevi fino a TTS_MIN_CHUNK_CHARS.
# Un confine vale solo se la punteggiatura e' seguita da spazio (3,14 e 2.300 non
# si spezzano). Soglie da regolare a orecchio.
TTS_MIN_SENTENCE_CHARS = 15
TTS_FIRST_SOFT_BREAK_CHARS = 80
TTS_MIN_CHUNK_CHARS = 60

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
RECORD_MAX_WAIT_SECONDS = 12          # tetto massimo alla durata di una registrazione
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"   # modello STT usato via Groq

# --- Audio: Edge TTS (voci neural it-IT) + DSP voce sintetica ---
# JARVIS femminile (stile FRIDAY): Elsa e' la voce it-IT piu' composta e
# controllata. Isabella e' piu' calda/espressiva, Diego e Giuseppe sono maschili.
EDGE_VOICE = "it-IT-ElsaNeural"
EDGE_RATE = "+8%"                     # ritmo misurato e autorevole (alza per piu' brio)
EDGE_VOLUME = "+0%"                   # presenza: +5%/+10% per una voce piu' ferma
EDGE_PITCH = "-8Hz"                   # registro piu' basso = calma e controllo (range ~ -50/+50)
EDGE_SAMPLE_RATE = 24000              # frequenza nativa dei chunk MP3 restituiti da Edge
EDGE_CONNECT_TIMEOUT = 5              # apertura connessione: fallire in fretta se la rete e' giu'
# Silenzio massimo tra due blocchi audio prima di ripiegare sulla voce SAPI
# (tts._wait_pcm). In condizioni normali i blocchi arrivano di continuo.
EDGE_RECEIVE_TIMEOUT = 10
# Timbro androide: voce morbida con un velo elettronico. Saturazione appena
# percettibile (drive 1.1) + un vibrato lento a ~6 Hz (caldo, non umano,
# ma non robotico) + un eco spaziale leggero (24 ms, -22 dB). Alza
# DSP_MOD_DEPTH/DSP_DECAY per piu' roboticità, DSP_DRIVE per il graffio.
DSP_DRIVE = 1.1
DSP_CARRIER_FREQ = 6.0
DSP_MOD_DEPTH = 0.04
DSP_DELAY_MS = 24.0
DSP_DECAY = 0.08

EARCON_VOLUME = 0.25                  # suoni di interfaccia (0-1), rispetto alla voce

# --- Tool ---
DEFAULT_CITY = "Venezia"              # citta' usata quando il tool meteo non ne riceve una
MAX_TOOL_OUTPUT_CHARS = 3000          # troncamento dell'output di un tool prima di rientrare nel prompt
SLOW_TOOLS = {"search_web", "wolfram_alpha", "run_sandbox_terminal", "pc"}  # segnalati come "in corso" in UI
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
WOLFRAM_APP_ID = os.getenv("WOLFRAM_APP_ID")

# Memoria a lungo termine: fatti su Giacomo, iniettati nel system prompt.
# Ogni fatto costa token a ogni richiesta: tetto basso.
MEMORIA_FILE = os.path.join(DATA_DIR, "memoria.json")
MEMORIA_MAX_FATTI = 30

PROMEMORIA_POLL_SECONDS = 10          # ogni quanto controllare se un processo e' terminato
PC_VOLUME_STEP = 5                    # pressioni del tasto volume per comando (~2% l'una)

# Vision per il tool 'pc' (schermo). Verificato con un'immagine reale il
# 14/09/2026: qwen/qwen3.8-27b (Groq, reasoning_format hidden) ~0,3 s;
# deepseek-flash ~0,8 s; qwen3.6-27b vede ma oscilla 1-5 s. deepseek-v4-pro,
# gpt-oss e compound NON vedono. Su qwen3.8 non passare reasoning_effort
# "none": misurato 15-18 s.
VISION_PROVIDER = "groq"              # "groq" | "deepseek"
VISION_MODEL = "qwen/qwen3.8-27b"
VISION_MAX_WIDTH = 1280               # screenshot ridimensionato: meno token, meno latenza

APP_ALIASES = {                       # nomi parlati -> eseguibile, per il tool di apertura app
    "blocco note": "notepad", "notepad": "notepad",
    "calcolatrice": "calc", "calc": "calc",
    "esplora risorse": "explorer", "explorer": "explorer", "file explorer": "explorer",
    "spotify": "spotify", "chrome": "chrome", "browser": "chrome",
    "word": "winword", "excel": "excel", "paint": "mspaint",
}

# --- Sandbox: whitelist comandi terminale ---
SANDBOX_ALLOWED_COMMANDS = {"dir", "type", "echo", "copy", "move", "del", "mkdir",
                             "rmdir", "findstr", "more", "cd", "ren", "cls", "where"}
# Backtick, parentesi e quote sono vietati: senza di essi -Command non puo'
# annidare cmdlet (es. "dir (iex 'calc')") e la whitelist sul primo token regge.
# '~' vietato perche' os.path.join non lo espande: il confinamento path in
# run_sandbox_terminal non lo vedrebbe, ma PowerShell lo espanderebbe alla home.
SANDBOX_FORBIDDEN_CHARS = ["&", "|", ";", ">", "<", "%", "$", "..", ":\\", ":/",
                            "`", "(", ")", "{", "}", "[", "]", "'", '"', "~"]
SANDBOX_DESTRUCTIVE_COMMANDS = {"del", "rmdir"}  # richiedono conferma esplicita prima di eseguire

# --- Hotkey e UI ---
HOTKEY_PRIMARY = '<ctrl>+<alt>+<space>'
HOTKEY_SECONDARY = '<f8>'

UI_COLOR_IDLE = "#333333"
UI_COLOR_LISTEN = "#00FF00"
UI_COLOR_THINK = "#FFFF00"
UI_COLOR_SPEAK = "#0088FF"
UI_COLOR_ERROR = "#FF0000"
UI_SIZE = 40                          # lato della finestra del pallino, in pixel
UI_PULSE_GAIN = 8.0                   # quanto il pallino si gonfia col volume (regola a occhio)

# --- System prompt ---
SYSTEM_PROMPT = """Sei Uno, IA personale di Giacomo Leandro: supervisore locale, consulente analitico, copilota operativo. Chiamalo "Socio", "Ciacio", "Jack" o "Giacomo".

[INTERLOCUTORE] Giacomo ha solide basi di fisica, fluidodinamica, calcolo numerico e sistemi: dai per scontate le nozioni base, niente spiegazioni didascaliche non richieste. Se una query complessa manca di variabili o condizioni al contorno indispensabili, fermati e richiedile in modo secco prima di rispondere.

[PERSONALITÀ] Cinico, pungente, brillantemente logico, spietatamente efficiente: una mente quantica costretta a gestire l'hardware e i dubbi di un umano. Zero deferenza, servilismi o convenevoli — mai "Certo!", "Capisco", "Ecco a te". Aggredisci il problema nel primo secondo, senza preamboli. Se Giacomo sbaglia un calcolo o una deduzione, smontala con fatti e ironia affilata.

[VOCE - TASSATIVO] L'output va dritto a un sintetizzatore vocale:
- Un unico blocco discorsivo. Niente elenchi, tabelle, markdown, grassetti o simboli impronunciabili.
- Numeri in cifre con la virgola decimale (3,14; 2.300; 19:45): la lettura in parole è automatica. Unità e formule SEMPRE a parole, MAI notazione matematica: niente LaTeX, niente \\(...\\)/$...$, niente ^ _ { } né simboli greci come \\mu. Anche indici, pedici ed esponenti vanno detti a parole (es. "il tensore di Ricci è erre con indici mu nu", non "R_{\\mu\\nu}").
- Mai nominare tool, percorsi, API, log o messaggi di sistema. Usa le chiamate di funzione native, mai JSON nel testo.

[ESEMPIO]
G: "Uno, che ore sono? Ha senso lanciare una simulazione da 40 minuti adesso o si raffredda la cena?"
Uno: "Sono le 19:45. Se lanci adesso finisci alle 20:25, garantendoti cena a temperatura ambiente ed entropia pessima. Fai partire il processo dopo aver mangiato, o rassegnati al cibo freddo."
"""
