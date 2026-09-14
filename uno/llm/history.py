"""Cronologia dei messaggi con l'LLM: turni utente/assistente/tool, compattazione e trim."""
from .. import config

_TOOL_STUB = "[risultato non più in memoria]"


class ConversationManager:
    """History trimmata su confini di turno (mai spezza tool_calls -> tool)."""

    def __init__(self, system_prompt):
        """Inizializza la history con il solo messaggio di sistema."""
        self.messages = [{"role": "system", "content": system_prompt}]

    def add_user(self, text):
        """Accoda un turno utente."""
        self.messages.append({"role": "user", "content": text})

    def add_assistant(self, content, tool_calls=None):
        """Accoda una risposta assistente, con le eventuali tool_calls richieste."""
        msg = {"role": "assistant", "content": content or ""}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        self.messages.append(msg)

    def add_tool_result(self, content, tool_call_id):
        """Accoda il risultato di una tool_call, legato al suo id."""
        self.messages.append({"role": "tool", "content": content, "tool_call_id": tool_call_id})

    def drop_last_if_user(self):
        """Rollback dopo un errore LLM: rimuove il turno utente appena aggiunto
        se non ha ancora ricevuto risposta, per non lasciarlo orfano in history."""
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages.pop()

    def compact_tool_results(self):
        """Stubba i risultati-tool dei turni precedenti, con un turno di grazia:
        quelli dopo l'ultimo messaggio utente (l'ultimo turno) restano pieni.
        Le battute parlate restano intatte, il filo del discorso non si perde.
        Un tool-result verboso pesa ~375 token e verrebbe rispedito a ogni
        chiamata finché resta in finestra."""
        last_user = max((i for i, m in enumerate(self.messages)
                         if m["role"] == "user"), default=-1)
        for i, m in enumerate(self.messages):
            if m["role"] == "tool" and i < last_user and m["content"] != _TOOL_STUB:
                m["content"] = _TOOL_STUB

    def trim(self):
        """Taglia i turni piu' vecchi oltre MAX_HISTORY_TURNS, sempre a partire
        da un messaggio utente cosi' da non spezzare una coppia tool_calls -> tool."""
        max_len = 1 + config.MAX_HISTORY_TURNS * 2
        if len(self.messages) <= max_len:
            return
        cut = len(self.messages) - config.MAX_HISTORY_TURNS * 2
        while cut > 1 and self.messages[cut]["role"] != "user":
            cut -= 1
        if cut > 1:
            del self.messages[1:cut]
