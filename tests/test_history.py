"""Test per uno.llm.history.ConversationManager."""
from uno import config
from uno.llm.history import ConversationManager


def test_conversation_manager_add_and_trim(monkeypatch):
    monkeypatch.setattr(config, "MAX_HISTORY_TURNS", 3)
    h = ConversationManager("sys")
    for t in range(5):
        h.add_user(f"domanda {t}")
        h.add_assistant(f"risposta {t}")

    h.trim()
    msgs = h.messages

    assert len(msgs) == 1 + 3 * 2
    assert msgs[0]["role"] == "system"
    assert msgs[1] == {"role": "user", "content": "domanda 2"}
    assert msgs[-1] == {"role": "assistant", "content": "risposta 4"}
