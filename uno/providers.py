"""Client OpenAI-compatibili (DeepSeek V4.1 Flash) con chiavi da config."""
from openai import OpenAI

from . import config

deepseek = OpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL,
                  timeout=config.REQUEST_TIMEOUT) if config.DEEPSEEK_API_KEY else None
