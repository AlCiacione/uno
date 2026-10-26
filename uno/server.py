"""Server di UNO per gli altri dispositivi: la stessa pipeline (Whisper -> LLM
-> voce PDA) servita via HTTP al widget di telefono e tablet (android/).

Ascolta su tutte le interfacce (da fuori casa via Tailscale); ogni richiesta
deve portare l'header `Authorization: Bearer <UNO_SERVER_TOKEN>`, altrimenti
401. Stdlib pura.

GET /ping: {"ok": true}, per provare indirizzo e token dall'app.

POST /chiedi: corpo = audio registrato (webm/ogg/mp4/m4a/wav) oppure testo
(text/plain). Risposta in streaming NDJSON, una riga per evento:
  {"utente": "..."}                 trascrizione di cio' che si e' detto
  {"testo": "...", "audio": "..."}  inizio di una frase + PCM int16 mono 24 kHz in base64
  {"audio": "..."}                  seguito della stessa frase, man mano che si sintetizza
  {"fine": true} | {"errore": "..."}
"""
import base64
import hmac
import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config
from .audio import tts
from .audio.whisper import transcribe_file
from .core import state
from .llm.groq_client import query_llm_stream
from .logging_setup import logger

_ESTENSIONI = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4", "audio/m4a": "m4a",
               "audio/aac": "m4a", "audio/mpeg": "mp3", "audio/wav": "wav"}


class _Handler(BaseHTTPRequestHandler):
    """Una richiesta = un turno di conversazione (stessa history della voce locale)."""

    def log_message(self, fmt, *args):
        """Access log nel log di debug, non su stderr."""
        logger.debug("[WEB] " + fmt % args)

    def _autorizzato(self):
        """Confronto a tempo costante col token; risponde 401 da solo se manca."""
        dato = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        if hmac.compare_digest(dato.encode(), config.SERVER_TOKEN.encode()):
            return True
        logger.warning(f"[WEB] richiesta senza token valido da {self.client_address[0]}")
        self.send_error(401)
        return False

    def do_GET(self):
        """Solo /ping: verifica di raggiungibilita' e token dall'app."""
        if self.path != "/ping":
            self.send_error(404)
            return
        if not self._autorizzato():
            return
        data = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        """Turno di conversazione: un solo turno alla volta, condiviso con l'hotkey del PC."""
        if self.path != "/chiedi":
            self.send_error(404)
            return
        if not self._autorizzato():
            return
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= config.SERVER_MAX_BYTES:
            self.send_error(413)
            return
        body = self.rfile.read(n)
        mime = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not state.processing_lock.acquire(blocking=False):
            self.send_error(409, "Uno sta gia' rispondendo")
            return
        try:
            state.stop_event.clear()
            tts.drain_pending()  # azzera anche l'aggancio alla voce SAPI del turno prima
            state.timing.clear()
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self._rispondi(body, mime)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            logger.info("[WEB] client disconnesso: turno interrotto")
        finally:
            state.set_status(config.UI_COLOR_IDLE)
            state.processing_lock.release()

    def _riga(self, obj):
        """Scrive un evento NDJSON e lo spinge subito al client."""
        self.wfile.write(json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n")
        self.wfile.flush()

    def _rispondi(self, body, mime):
        """Trascrive (se audio), poi LLM e sintesi in pipeline: mentre una frase
        viaggia verso il telefono, le successive si stanno gia' sintetizzando."""
        if mime.startswith("text/"):
            testo = body.decode("utf-8", "replace").strip()
        else:
            state.set_status(config.UI_COLOR_THINK)
            ext = _ESTENSIONI.get(mime, "webm")
            testo = transcribe_file((f"audio.{ext}", body, mime or "audio/webm"))
        if not testo:
            self._riga({"errore": "Non ho capito."})
            return
        self._riga({"utente": testo})

        frasi = queue.Queue(maxsize=3)  # come la coda TTS locale: niente sintesi troppo in anticipo

        def produci():
            """Thread LLM: accoda (frase, sintesi gia' avviata); None = fine."""
            try:
                for frase in query_llm_stream(testo):
                    frasi.put((frase, tts.avvia_sintesi(frase)))
            finally:
                frasi.put(None)

        threading.Thread(target=produci, daemon=True).start()
        try:
            while (voce := frasi.get()) is not None:
                frase, fut = voce
                # Il primo blocco porta anche il testo; gli altri solo audio.
                riga = {"testo": frase}
                for pcm in tts.blocchi_sintesi(frase, fut):
                    riga["audio"] = base64.b64encode(pcm.tobytes()).decode()
                    self._riga(riga)
                    riga = {}
            self._riga({"fine": True})
        except BaseException:
            # Client sparito (o altro errore): ferma l'LLM e svuota la coda, cosi'
            # il produttore non resta bloccato su put() e chiude la history pulita.
            state.stop_event.set()
            while (voce := frasi.get()) is not None:
                voce[1].cancel()
            raise


def avvia():
    """Avvia il server in un thread daemon; se la porta e' occupata lo segnala e basta."""
    if not config.SERVER_TOKEN:
        logger.warning("[WEB] UNO_SERVER_TOKEN mancante in .env: server per i widget non avviato")
        return
    try:
        server = ThreadingHTTPServer((config.SERVER_HOST, config.SERVER_PORT), _Handler)
    except OSError as e:
        logger.warning(f"[WEB] server non avviato su {config.SERVER_HOST}:{config.SERVER_PORT}: {e}")
        return
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info(f"[WEB] in ascolto su http://{config.SERVER_HOST}:{config.SERVER_PORT}")
