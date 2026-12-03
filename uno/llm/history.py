"""Cronologia dei messaggi con l'LLM: turni utente/assistente e trim."""
from .. import config


class ConversationManager:
    """History trimmata su confini di turno."""

    def __init__(self, system_prompt):
        """Inizializza la history con il solo messaggio di sistema."""
        self.messages = [{"role": "system", "content": system_prompt}]

    def add_user(self, text):
        """Accoda un turno utente."""
        self.messages.append({"role": "user", "content": text})

    def add_assistant(self, content):
        """Accoda una risposta assistente."""
        self.messages.append({"role": "assistant", "content": content or ""})

    def trim(self):
        """Taglia i turni piu' vecchi oltre MAX_HISTORY_TURNS, a partire da un turno utente."""
        max_len = 1 + config.MAX_HISTORY_TURNS * 2
        if len(self.messages) <= max_len:
            return
        cut = len(self.messages) - config.MAX_HISTORY_TURNS * 2
        while cut > 1 and self.messages[cut]["role"] != "user":
            cut -= 1
        if cut > 1:
            del self.messages[1:cut]
