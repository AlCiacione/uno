from .. import config


class ConversationManager:
    """History trimmata su confini di turno (mai spezza tool_calls -> tool)."""

    def __init__(self, system_prompt):
        self.messages = [{"role": "system", "content": system_prompt}]

    def add_user(self, text):
        self.messages.append({"role": "user", "content": text})

    def add_assistant(self, content, tool_calls=None):
        msg = {"role": "assistant", "content": content or ""}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        self.messages.append(msg)

    def add_tool_result(self, content, tool_call_id=None):
        msg = {"role": "tool", "content": content}
        if tool_call_id:
            msg["tool_call_id"] = tool_call_id
        self.messages.append(msg)

    def drop_last_if_user(self):
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages.pop()

    def trim(self):
        max_len = 1 + config.MAX_HISTORY_TURNS * 2
        if len(self.messages) <= max_len:
            return
        cut = len(self.messages) - config.MAX_HISTORY_TURNS * 2
        while cut > 1 and self.messages[cut]["role"] != "user":
            cut -= 1
        if cut > 1:
            del self.messages[1:cut]
