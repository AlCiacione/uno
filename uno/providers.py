from openai import OpenAI

from . import config

groq = OpenAI(api_key=config.GROQ_API_KEY, base_url=config.GROQ_BASE_URL,
              timeout=config.REQUEST_TIMEOUT)
deepseek = OpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL,
                   timeout=config.REQUEST_TIMEOUT) if config.DEEPSEEK_API_KEY else None
