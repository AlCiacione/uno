"""Istanzia i client OpenAI-compatibili verso Groq e DeepSeek, con le chiavi lette dalla config."""
from openai import OpenAI

from . import config

if not config.GROQ_API_KEY:
    raise RuntimeError("GROQ_API_KEY mancante: impostala nel file .env")

groq = OpenAI(api_key=config.GROQ_API_KEY, base_url=config.GROQ_BASE_URL,
              timeout=config.REQUEST_TIMEOUT)
deepseek = OpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL,
                   timeout=config.REQUEST_TIMEOUT) if config.DEEPSEEK_API_KEY else None
