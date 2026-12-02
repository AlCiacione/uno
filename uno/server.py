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
Il testo delle frasi e' quello del modello (cifre, simboli); la voce lo legge ripulito.
Con l'header `X-Uno-Voce: no` le frasi arrivano senza audio (chat da leggere).

POST /leggi: corpo = testo (text/plain); risposta NDJSON di soli {"audio": ...} e
{"fine": true}. Sintesi pura, senza LLM: per ascoltare una risposta gia' letta.
"""
import base64
import hmac
import io
import json
import os
import queue
import re
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from . import config
from .audio import tts
from .audio.whisper import transcribe_file
from .core import state
from .llm.groq_client import query_llm_stream
from .llm import live
from .logging_setup import logger
from .text_processing import clean_text_for_tts, split_ready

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
        if self.path not in ("/chiedi", "/leggi"):
            self.send_error(404)
            return
        if not self._autorizzato():
            return
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= config.SERVER_MAX_BYTES:
            self.send_error(413)
            return
        t0 = time.perf_counter()
        body = self.rfile.read(n)
        if self.path == "/leggi":
            self._leggi(body.decode("utf-8", "replace"))
            return
        self._tempi = {"ricevuto": time.perf_counter() - t0}
        mime = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not state.processing_lock.acquire(blocking=False):
            self.send_error(409, "Uno sta gia' rispondendo")
            return
        try:
            state.phase = state.AgentPhase.THINKING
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
            state.phase = state.AgentPhase.IDLE
            state.set_status(config.UI_COLOR_IDLE)
            state.processing_lock.release()
            # Tempi misurati dalla fine della ricezione dell'audio (la registrazione
            # sul telefono e il silenzio finale non sono visibili da qui).
            t = self._tempi
            ric = t.pop("ricevuto")
            logger.info(f"LATENZA WEB ricezione={ric:.2f}s ({n / 1024:.0f} KB da {self.client_address[0]}) "
                        + " ".join(f"{k}={v:.2f}s" for k, v in t.items()) + _livello(body, mime))

    def _riga(self, obj):
        """Scrive un evento NDJSON e lo spinge subito al client."""
        self.wfile.write(json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n")
        self.wfile.flush()

    def _leggi(self, testo):
        """Solo voce, senza LLM ne' history: per ascoltare una risposta gia' letta."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            for frase in _frasi(clean_text_for_tts(testo)):
                for pcm in tts.blocchi_sintesi(frase, tts.avvia_sintesi(frase)):
                    self._riga({"audio": base64.b64encode(pcm.tobytes()).decode()})
            self._riga({"fine": True})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            logger.info("[WEB] client disconnesso durante la lettura")

    def _rispondi_live(self, body, mime):
        """Turno col motore Live (audio WAV 16 kHz o testo, risposta a voce). False se
        Live e' giu' prima del primo audio: allora il turno lo rifa' il motore classico."""
        if mime.startswith("text/"):
            kw = {"testo": body.decode("utf-8", "replace").strip()}
        else:
            with open(os.path.join(config.DATA_DIR, "ultimo_audio_web.wav"), "wb") as f:
                f.write(body)
            try:
                with wave.open(io.BytesIO(body)) as w:
                    if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                        return False
                    kw = {"audio16": np.frombuffer(w.readframes(w.getnframes()), np.int16)}
            except (wave.Error, EOFError):
                return False
        state.set_status(config.UI_COLOR_THINK)
        try:
            eventi = live.avvia(**kw)
        except live.LiveGiu:
            return True if state.stop_event.is_set() else False
        utente, detto = "", ""
        try:
            for tipo, dato in eventi:
                if tipo == "utente":
                    utente = dato
                elif tipo == "testo":
                    detto += dato
                elif len(dato):
                    riga = {"audio": base64.b64encode(dato.tobytes()).decode()}
                    # Il testo viaggia a frasi intere: la trascrizione arriva a pezzetti.
                    fine = max((m.end() for m in _FINE_FRASE_RE.finditer(detto)), default=0)
                    if fine:
                        riga["testo"], detto = detto[:fine].strip(), detto[fine:]
                    self._riga(riga)
                    self._tempi.setdefault("primo_audio", time.perf_counter() - self._t_inizio)
            if detto.strip():
                self._riga({"testo": detto.strip()})
            if utente:
                self._riga({"utente": utente})
            self._riga({"fine": True})
        finally:
            eventi.close()
        return True

    def _rispondi(self, body, mime):
        """Trascrive (se audio), poi LLM e sintesi in pipeline: mentre una frase
        viaggia verso il telefono, le successive si stanno gia' sintetizzando.
        Con 'X-Uno-Voce: no' manda solo il testo (chat da leggere)."""
        voce = (self.headers.get("X-Uno-Voce") or "si").lower() != "no"
        self._t_inizio = time.perf_counter()
        if voce and live.disponibile() and (mime.startswith("text/") or mime == "audio/wav"):
            if self._rispondi_live(body, mime):
                return
        if mime.startswith("text/"):
            testo = body.decode("utf-8", "replace").strip()
        else:
            state.set_status(config.UI_COLOR_THINK)
            ext = _ESTENSIONI.get(mime, "webm")
            # Ultimo audio ricevuto, sovrascritto ogni volta: per controllarne volume e qualita'.
            with open(os.path.join(config.DATA_DIR, f"ultimo_audio_web.{ext}"), "wb") as f:
                f.write(body)
            testo = transcribe_file((f"audio.{ext}", body, mime or "audio/webm"))
        self._tempi["stt"] = time.perf_counter() - self._t_inizio
        if not testo:
            self._riga({"errore": "Non ho capito."})
            return
        self._riga({"utente": testo})

        frasi = queue.Queue(maxsize=3)  # come la coda TTS locale: niente sintesi troppo in anticipo

        def produci():
            """Thread LLM: accoda (frase da mostrare, testo da dire, sintesi gia' avviata
            o None); None = fine. Il testo mostrato tiene cifre e simboli."""
            try:
                for frase in query_llm_stream(testo, pulisci=str.strip):
                    detta = clean_text_for_tts(frase) if voce else ""
                    frasi.put((frase, detta, tts.avvia_sintesi(detta) if detta else None))
            finally:
                frasi.put(None)

        threading.Thread(target=produci, daemon=True).start()
        try:
            while (item := frasi.get()) is not None:
                frase, detta, fut = item
                # Il primo blocco porta anche il testo; gli altri solo audio.
                riga = {"testo": frase}
                for pcm in (tts.blocchi_sintesi(detta, fut) if fut else ()):
                    riga["audio"] = base64.b64encode(pcm.tobytes()).decode()
                    self._riga(riga)
                    self._tempi.setdefault("primo_audio", time.perf_counter() - self._t_inizio)
                    riga = {}
                if riga:  # frase senza audio (modalita' testo)
                    self._riga(riga)
                    self._tempi.setdefault("primo_testo", time.perf_counter() - self._t_inizio)
            self._riga({"fine": True})
        except BaseException:
            # Client sparito (o altro errore): ferma l'LLM e svuota la coda, cosi'
            # il produttore non resta bloccato su put() e chiude la history pulita.
            state.stop_event.set()
            while (item := frasi.get()) is not None:
                if item[2]:
                    item[2].cancel()
            raise


_FINE_FRASE_RE = re.compile(r'[.!?…](?=\s)')


def _frasi(testo):
    """Spezza un testo lungo in frasi, cosi' la prima si sente subito."""
    frasi, resto = [], testo
    while True:
        pezzo, resto = split_ready(resto, first=not frasi)
        if pezzo is None:
            return [f for f in frasi + [resto] if f.strip()]
        frasi.append(pezzo)


def _livello(body, mime):
    """' picco=.. rms=..' in dBFS se l'audio e' un WAV PCM 16 bit, altrimenti ''."""
    if mime != "audio/wav":
        return ""
    try:
        with wave.open(io.BytesIO(body)) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        db = lambda v: 20 * np.log10(max(v, 1e-6))  # noqa: E731
        return f" picco={db(np.abs(x).max()):.0f}dBFS rms={db(np.sqrt(np.mean(x * x))):.0f}dBFS"
    except Exception:
        return ""


_httpd = None


def avvia():
    """Avvia il server in un thread daemon; se la porta e' occupata lo segnala e basta."""
    global _httpd
    if not config.SERVER_TOKEN:
        logger.warning("[WEB] UNO_SERVER_TOKEN mancante in .env: server per i widget non avviato")
        return
    try:
        server = ThreadingHTTPServer((config.SERVER_HOST, config.SERVER_PORT), _Handler)
    except OSError as e:
        logger.warning(f"[WEB] server non avviato su {config.SERVER_HOST}:{config.SERVER_PORT}: {e}")
        return
    server.daemon_threads = True
    _httpd = server
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info(f"[WEB] in ascolto su http://{config.SERVER_HOST}:{config.SERVER_PORT}")


def ferma():
    """Arresta il server HTTP in modo pulito allo shutdown."""
    global _httpd
    srv = _httpd
    _httpd = None
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
