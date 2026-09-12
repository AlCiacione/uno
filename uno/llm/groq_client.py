import json
import re
import threading
import time
import winsound

from openai import APIError

from .. import config, providers
from ..core import state
from ..logging_setup import conv_logger, logger, tools_logger
from ..text_processing import clean_text_for_tts, is_coding_request
from ..tools.tools import AVAILABLE_TOOLS, TOOLS_SCHEMA

from .history import ConversationManager

history = ConversationManager(config.SYSTEM_PROMPT)


def _select_provider(user_text):
    """Coding pesante -> DeepSeek (nessun tetto giornaliero); il resto -> Groq."""
    if is_coding_request(user_text) and providers.deepseek is not None:
        return providers.deepseek, config.DEEPSEEK_MODEL, {}
    effort = config.GROQ_REASONING_EFFORT_COMPLEX if is_coding_request(user_text) \
        else config.GROQ_REASONING_EFFORT_SIMPLE
    return providers.groq, config.GROQ_MODEL, {"reasoning_effort": effort,
                                                "reasoning_format": config.GROQ_REASONING_FORMAT}


def _create_completion(client, extra_body, **kwargs):
    last_err = None
    for attempt in range(config.MAX_RETRIES + 1):
        try:
            return client.chat.completions.create(extra_body=extra_body or None, **kwargs)
        except APIError as e:
            last_err = e
            if attempt < config.MAX_RETRIES:
                time.sleep(0.5 * (attempt + 1))
    raise last_err


def _parse_tool_args(raw_args):
    if isinstance(raw_args, str):
        try:
            return json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError:
            return {}
    return raw_args if isinstance(raw_args, dict) else {}


def _stream_and_speak(client, model, extra, use_tools, result):
    """Una chiamata in streaming: yield di ogni frase pronta per il TTS.
    Popola 'result' con tool_calls / full_reply."""
    stream = _create_completion(
        client=client, extra_body=extra, model=model, messages=history.messages,
        tools=TOOLS_SCHEMA if use_tools else None,
        temperature=config.LLM_TEMPERATURE, top_p=config.LLM_TOP_P,
        max_tokens=config.LLM_MAX_TOKENS, stream=True,
    )

    full_reply, sentence = "", ""
    tool_calls_acc = {}
    first_token = True

    for chunk in stream:
        if state.stop_event.is_set():
            break
        delta = chunk.choices[0].delta

        if delta.tool_calls:
            for tc in delta.tool_calls:
                slot = tool_calls_acc.setdefault(tc.index, {"id": tc.id, "name": "", "arguments": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["arguments"] += tc.function.arguments
            continue

        token = delta.content or ""
        if not token:
            continue
        if first_token:
            state.set_status(config.UI_COLOR_SPEAK)
            first_token = False

        full_reply += token
        sentence += token
        if re.search(r'[.!?\n,:]\s*$', sentence) and len(sentence.strip()) > 15:
            cleaned = clean_text_for_tts(sentence)
            if cleaned:
                yield cleaned
            sentence = ""

    if not tool_calls_acc and sentence.strip() and not state.stop_event.is_set():
        cleaned = clean_text_for_tts(sentence)
        if cleaned:
            yield cleaned

    result['tool_calls'] = [
        {"id": v["id"] or f"call_{i}", "type": "function",
         "function": {"name": v["name"], "arguments": v["arguments"]}}
        for i, v in tool_calls_acc.items()
    ] if tool_calls_acc else None
    result['full_reply'] = full_reply


def _run_tool_calls(tool_calls, content):
    history.add_assistant(content, tool_calls)
    for tc in tool_calls:
        if state.stop_event.is_set():
            return
        fn_name = tc["function"]["name"]
        fn_args = _parse_tool_args(tc["function"]["arguments"])
        tools_logger.info(f"CHIAMATA: {fn_name} args={fn_args}")
        if fn_name in config.SLOW_TOOLS:
            threading.Thread(target=winsound.Beep, args=(1400, 40), daemon=True).start()
        fn = AVAILABLE_TOOLS.get(fn_name)
        try:
            tool_result = fn(**fn_args) if fn else f"Strumento '{fn_name}' sconosciuto."
        except Exception as e:
            tool_result = f"Errore in {fn_name}: {e}"
        tool_result = str(tool_result)[:config.MAX_TOOL_OUTPUT_CHARS]
        tools_logger.info(f"RISULTATO {fn_name}: {tool_result}")
        history.add_tool_result(tool_result, tc["id"])


def _finalize_reply(full_reply):
    if full_reply.strip():
        history.add_assistant(full_reply.strip())
        conv_logger.info(f"UNO: {full_reply.strip()}")
    history.trim()


def query_llm_stream(user_text):
    """Routing provider + loop tool-call: generator di frasi TTS-ready."""
    client, model, extra = _select_provider(user_text)
    history.add_user(user_text)
    conv_logger.info(f"UTENTE: {user_text} (modello={model})")

    try:
        for _ in range(config.MAX_TOOL_HOPS):
            if state.stop_event.is_set():
                return
            result = {}
            yield from _stream_and_speak(client, model, extra, use_tools=True, result=result)
            if state.stop_event.is_set():
                return

            tool_calls = result.get('tool_calls')
            if not tool_calls:
                _finalize_reply(result.get('full_reply', ''))
                return
            _run_tool_calls(tool_calls, result.get('full_reply', ''))
            if state.stop_event.is_set():
                return

        history.add_tool_result("Limite chiamate strumenti raggiunto.")
        result = {}
        yield from _stream_and_speak(client, model, extra, use_tools=False, result=result)
        if state.stop_event.is_set():
            return
        _finalize_reply(result.get('full_reply', ''))

    except Exception as e:
        logger.error(f"Errore LLM: {e}")
        state.set_status(config.UI_COLOR_ERROR)
        history.drop_last_if_user()
