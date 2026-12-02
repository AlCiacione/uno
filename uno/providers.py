"""Client OpenAI-compatibili (DeepSeek V4.1 Flash + opzionali) con chiavi da config."""
from openai import OpenAI

from . import config

deepseek = OpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL,
                  timeout=config.REQUEST_TIMEOUT) if config.DEEPSEEK_API_KEY else None
groq = OpenAI(api_key=config.GROQ_API_KEY, base_url=config.GROQ_BASE_URL,
              timeout=config.REQUEST_TIMEOUT) if config.GROQ_API_KEY else None
openrouter = OpenAI(api_key=config.OPENROUTER_API_KEY, base_url=config.OPENROUTER_BASE_URL,
                    timeout=config.REQUEST_TIMEOUT) if config.OPENROUTER_API_KEY else None
