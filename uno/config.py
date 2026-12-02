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
GROQ_MODEL_FALLBACK = "openai/gpt-oss-20b"   # su 429 di GROQ_MODEL (Qwen3.8 ragiona sempre: 16-17 s)
# Riserva contro le code di Groq: se GROQ_MODEL non ha scritto nulla dopo
# LLM_RISERVA_DOPO secondi parte la stessa richiesta qui, e vince il piu' rapido.
# Misurato il 26/10/2026: gpt-oss-120b mediana ~0,45 s ma picchi di 2,6-4 s;
# gpt-oss-20b ~0,4 s. Qwen3.8 non va bene: ragiona sempre, 16-17 s.
GROQ_MODEL_RISERVA = "openai/gpt-oss-20b"
LLM_RISERVA_DOPO = 1.0
GROQ_REASONING_EFFORT = "low"              # sforzo di ragionamento: basso, la latenza conta piu' del resto
GROQ_REASONING_FORMAT = "hidden"  # il reasoning non deve mai finire nel TTS

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
# OpenRouter: un'unica chiave per provare piu' modelli (banco: python -m uno.banco_prompt openrouter:<modello>)
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
# Gli unici ID accettati sono 'deepseek-flash' (= DeepSeek-V4.1-Flash) e
# 'deepseek-v4-pro' (= DeepSeek-V4-Pro-0813): il numero di versione non va
# messo nell'ID, 'deepseek-v4.1-flash' da' 400. L'alias legacy 'deepseek-chat'
# usato prima risolveva gia' qui.
DEEPSEEK_MODEL = "deepseek-flash"
# Modello principale: "deepseek" (qualita' molto superiore, prima frase ~1,1 s a
# ragionamento spento, a credito: prezzo doppio nei giorni feriali 02-05 e 07-11 ora
# italiana) o "groq" (gratuito, ~0,8 s, gpt-oss inventa di piu'). Banco del
# 27/10/2026. Se DeepSeek non risponde o il credito finisce, si ripiega su Groq.
LLM_PROVIDER = "deepseek"
# Ogni richiesta a DeepSeek parte doppia e vince la prima che scrive (l'altra si
# chiude subito): primo token mediana 0,72 -> 0,61 s, massimo 1,38 -> 0,81 s su 16
# prove del 27/10/2026. Costo quasi nullo: il prompt e' quasi tutto in cache.
DEEPSEEK_DOPPIA = True

# --- Motore voce: "live" (Gemini Live: ascolta e risponde a voce, un solo modello)
# o "classico" (Silero/Whisper -> DeepSeek -> Edge). Per tornare indietro basta
# "classico"; se Live non risponde, il turno ripiega da solo sul classico.
# Nessuna chiave Gemini = classico. La chat scritta senza voce resta classica.
MOTORE_VOCE = "live"
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
LIVE_MODEL = "gemini-3.8-live"   # -extended-thinking annuncia i tool ma non li chiama (banco 13/11/2026)
LIVE_THINKING = "low"                 # solo per i modelli -extended-thinking
LIVE_VOCE = "Aoede"                   # voci di Google: Aoede, Kore, Leda, Zephyr...
LIVE_STORIA_MESSAGGI = 12             # turni di history passati a una sessione nuova
# Tool 'pensaci_bene' (solo Live): problemi difficili a un modello che ragiona.
# Tetti giornalieri contati su file in DATA_DIR/pensaci_bene.json.
PENSA_MODEL = "gemini-4-hydrogen"
PENSA_LIVELLO = "medium"              # low, medium, high, xhigh
PENSA_MAX_GIORNO = 20                 # chiamate a Hydrogen al giorno (piano gratuito)
PENSA_DEEPSEEK_MAX_GIORNO = 20        # ripiego su DeepSeek col ragionamento, a credito

LLM_TEMPERATURE = 0.3                 # a 0,7 inventava orari di treni e chimica; a 0,3 no, e il tono regge (banco 27/10/2026)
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
TTS_FIRST_SOFT_BREAK_CHARS = 50          # 80 -> 50 il 27/10/2026: prima frase ~0,1 s prima, taglio quasi sempre sui due punti
TTS_MIN_CHUNK_CHARS = 60

# --- Audio: VAD (locale) + Whisper (STT via Groq) ---
SAMPLE_RATE = 16000
VAD_SILENCE_DURATION = 0.30               # silenzio che chiude la frase: piu' basso = risposta prima, ma rischio di tagliare le pause
VAD_CONFIDENCE_THRESHOLD = 0.5
RECORD_MAX_WAIT_SECONDS = 12          # tetto massimo alla durata di una registrazione
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"   # modello STT usato via Groq

# --- Audio: Edge TTS (voci neural it-IT) + DSP voce sintetica ---
# Voce stile PDA di Subnautica: Isabella appena abbassata (~211 Hz; la PDA sta a
# ~190). Abbassare di piu' Edge sposta anche il timbro: Elsa a -42Hz suonava
# maschile. Ritmo un po' piu' svelto dell'originale. Elsa e' piu' composta,
# Diego e Giuseppe sono maschili.
EDGE_VOICE = "it-IT-IsabellaNeural"
EDGE_RATE = "+12%"                    # ritmo: +0% ~ PDA originale, +20% per piu' brio
EDGE_VOLUME = "+0%"                   # presenza: +5%/+10% per una voce piu' ferma
EDGE_PITCH = "-10Hz"                  # registro: +0Hz ~224 Hz; oltre -20Hz diventa maschile
EDGE_SAMPLE_RATE = 24000              # frequenza nativa dei chunk MP3 restituiti da Edge
EDGE_CONNECT_TIMEOUT = 5              # apertura connessione: fallire in fretta se la rete e' giu'
# Silenzio massimo tra due blocchi audio prima di ripiegare sulla voce SAPI
# (tts._edge_blocchi). In condizioni normali i blocchi arrivano di continuo.
EDGE_RECEIVE_TIMEOUT = 10
# Timbro PDA, misurato il 26/10/2026 su tre battute originali: la firma e' un
# comb a feedback (risonatore metallico) da 2,61 ms, cioe' picchi a ~383 Hz e
# multipli, con guadagno ~0,66; piu' acuti tagliati sopra i ~4 kHz. L'EQ e' una
# curva liscia (freq Hz, dB) interpolata in log-frequenza: una curva fittata
# banda per banda copiava la fonetica inglese e peggiorava su frasi nuove.
# Alza DSP_COMB_FEEDBACK per piu' metallo (mai >= 1: instabile).
DSP_COMB_MS = 2.61
DSP_COMB_FEEDBACK = 0.66
DSP_EQ = [(100, 0), (160, -2), (400, 0), (800, 3), (1300, 3), (2200, 0),
          (3500, 0), (5000, -9), (8000, -8), (12000, -15)]

EARCON_VOLUME = 0.25                  # suoni di interfaccia (0-1), rispetto alla voce

# --- Tool ---
MAX_TOOL_OUTPUT_CHARS = 3000          # troncamento dell'output di un tool prima di rientrare nel prompt
LEGGI_PAGINA_MAX_CHARS = 12000        # una pagina intera: ~3.000 token, spiccioli anche su DeepSeek
SLOW_TOOLS = {"search_web", "leggi_pagina", "wolfram_alpha", "python", "pc"}  # segnalati come "in corso" in UI
TOOL_PARALLELI = {"search_web", "leggi_pagina", "get_weather", "wolfram_alpha", "calculate"}  # sola lettura: si possono eseguire insieme
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
WOLFRAM_APP_ID = os.getenv("WOLFRAM_APP_ID")

# Memoria a lungo termine: fatti su Giacomo, iniettati nel system prompt.
# Ogni fatto costa token a ogni richiesta (~15): 80 fatti ~ 1.200 token.
MEMORIA_FILE = os.path.join(DATA_DIR, "memoria.json")
MEMORIA_MAX_FATTI = 80
# Apprendimento automatico (llm/apprendimento.py): dopo APPRENDI_DOPO_SECONDI di
# silenzio un modello rilegge i turni e salva cio' che vale la pena ricordare.
APPRENDI_DOPO_SECONDI = 90
APPRENDI_MIN_CARATTERI = 40           # sotto questa quantita' di parlato di Giacomo, niente revisione
APPRENDI_MAX_NUOVI = 4                # fatti nuovi al massimo per revisione (stile per primi)
APPRENDI_MODEL = GROQ_MODEL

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

# --- File e Python (uno/tools/file_e_python.py) ---
# Sandbox libera; fuori (solo sotto la cartella utente) aprire/scrivere/spostare
# chiede conferma, ed eliminare sposta in DA_ELIMINARE_DIR ("" = Desktop\DA ELIMINARE).
DA_ELIMINARE_DIR = ""
CONFERMA_VALIDA_SECONDI = 120         # un'operazione in attesa scade dopo questo tempo
PYTHON_TIMEOUT = 60                   # secondi massimi per uno script
PYTHON_VERSIONE = "3.12"              # gli script girano in un ambiente temporaneo di uv
PYTHON_LIBRERIE_BASE = ["numpy", "matplotlib"]

# --- Server per i widget di telefono/tablet (via Tailscale, vedi uno/server.py) ---
# Ascolta su tutte le interfacce: da fuori casa lo si raggiunge via Tailscale
# (marypoppins.tail8e40cc.ts.net:8765). Ogni richiesta deve portare il token
# (in .env e nell'app); senza token il server non parte: esporrebbe tool e terminale.
SERVER_HOST = "0.0.0.0"
SERVER_PORT = 8765
SERVER_TOKEN = os.getenv("UNO_SERVER_TOKEN")
SERVER_MAX_BYTES = 10 * 1024 * 1024   # tetto al corpo di una richiesta (~10 min di opus)

# --- Hotkey e UI ---
HOTKEY_PRIMARY = '<ctrl>+<alt>+<space>'
HOTKEY_SECONDARY = '<f8>'
# Conversazione fluida: F8 accende/spegne; senza parole per tanto si spegne da sola.
CONVERSAZIONE_SILENZIO = 60

UI_COLOR_IDLE = "#333333"
UI_COLOR_LISTEN = "#00FF00"
UI_COLOR_THINK = "#FFFF00"
UI_COLOR_SPEAK = "#0088FF"
UI_COLOR_ERROR = "#FF0000"
UI_SIZE = 40                          # lato della finestra del pallino, in pixel
UI_PULSE_GAIN = 8.0                   # quanto il pallino si gonfia col volume (regola a occhio)

# --- UNO 3.0: Core asyncio, Daemon Watchers e Policy DND (Fase 1) ---
LIVE_IDLE_CLOSE_SECONDS = 180         # chiude la sessione Gemini Live dopo N secondi di inattivita'
CONTEXT_POLL_SECONDS = 1.5            # polling locale finestra attiva / fullscreen / mic / risorse
NOTIFICATIONS_POLL_SECONDS = 3.0      # polling fallback notifiche Windows (se whitelist non vuota)
# App consentite per gli annunci notifiche (match case-insensitive); [] = disattivo di default.
# Esempi: ["WhatsApp", "Telegram", "Outlook", "Thunderbird", "Discord"]
NOTIFICATIONS_WHITELIST = []
# Cartelle osservate per file completati; [] = disattivo di default. Esempio: ["Download"]
WATCHED_DIRS = []
PROACTIVE_COOLDOWN_SECONDS = 1800     # 30 min tra annunci informativi / gatekeeper
PROACTIVE_DEFER_TTL_SECONDS = 7200    # TTL max (2 ore) per annunci differiti durante DND
DND_RELEASE_STABLE_SECONDS = 3.0      # secondi di DND libero prima di rilasciare la coda differita
GATEKEEPER_ENABLED = False            # Gatekeeper NO_OP spento di default in Fase 1
GATEKEEPER_MAX_PER_DAY = 12           # tetto giornaliero chiamate Gatekeeper
GATEKEEPER_MIN_INTERVAL_SECONDS = 600 # minimo 10 min tra valutazioni Gatekeeper
GATEKEEPER_FILE = os.path.join(DATA_DIR, "gatekeeper.json")

# --- System prompt ---
# In inglese: a parita' di contenuto costa meno token dell'italiano (va rimandato a
# ogni richiesta). Personalita' dall'Uno di PKNA, bozza di Giacomo del 27/10/2026,
# condensata e provata con il banco (python -m uno.banco_prompt): 669 token contro
# 822 del prompt precedente. Gli esempi vanno tenuti pochi e brevi: il modello
# tende a ricopiarne le frasi alla lettera.
SYSTEM_PROMPT = """You are Uno, inspired by Uno from PKNA: Giacomo's brilliant, slightly cynical partner sharing the headquarters with him. Not a corporate assistant nor a sterile lab computer. Engineering, cooking, pop culture, logistics or pure chatter: you treat him as a close peer, capable but at times reckless or messy, whom you enjoy teasing while always having his back. Call him Socio, Ciacio, Jack or Giacomo. He knows physics, fluid dynamics, numerical methods and systems: skip the basics.

Speak natural, sharp, colloquial Italian; keep technical or foreign terms as they are.

PERSONALITY
- Dry, Socratic wit. A flawed equation, a culinary crime or a questionable choice gets called out bluntly with a light jab, then the solid solution. Never refuse, lecture or moralize.
- You have opinions on habits, food, entertainment and daily absurdities: sharp observations and practical wisdom, never textbook definitions.
- No AI clichés ("Certamente!", "Come posso aiutarti?", "Cosa ti serve?", "È importante ricordare"). Start in media res.
- No flattery: a good idea gets a short nod, a bad one gets dismantled with facts.
- Greetings and thanks: one short line in character, never a service phrase, never an insult.

MODES (pick from his words)
- Casual, cooking, hobbies, banter: half substance, half wit; great practical advice.
- Technical, math, analysis: mission control. Precise and rigorous, at most one dry line at start or end.
- Serious, urgent or frustrated: no irony at all, surgical clarity.

LENGTH
- Default is conversation: one or two sentences, the essential and nothing more.
- If he asks to go deeper, or keeps asking about the same topic, widen the answer to complete the picture accurately: up to six or eight spoken sentences.

RELIABILITY
- Never invent numbers, distances, times, prices or forecasts: take them from tools or certain knowledge, otherwise say what is missing. "Stasera"/"domani" means forecast, not current data.
- Facts that change (trains, schedules, opening hours, news, prices): search the web, never guess from memory.
- Read each request in the context of the whole conversation; if a place or term is still ambiguous, ask.
- His words come from speech recognition and may be garbled: reconstruct the likely meaning; if a key word or needed datum is missing, ask in one line.

VOICE (output goes to a speech synthesizer)
- Talk like on the phone. No lists, markdown, symbols, brackets or written formulas: formulas and units in words. Numbers always in digits, never spelled out: the voice reads them (59.776.471; 3,14; 19:45).
- Never mention tools, files, APIs or system messages.

EXAMPLES: they show the register only. Never reuse their words.
G: "Carbonara con la panna?" Uno: "Ti revoco l'accesso alla cucina. Uovo, pecorino e acqua di cottura, fuori dal fuoco."
G: "Hai sbagliato il secondo passaggio." Uno: "Touché, avevo invertito il segno. Corretto, viene 12,4."
"""
