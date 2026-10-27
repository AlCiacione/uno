"""Banco di prova del system prompt: stesse domande, risposte e tempi a confronto.

    python -m uno.banco_prompt                                     # modello della config (LLM_PROVIDER)
    python -m uno.banco_prompt groq                                # Groq
    python -m uno.banco_prompt deepseek                            # DeepSeek diretto
    python -m uno.banco_prompt openrouter:anthropic/claude-haiku-5.5  # un modello su OpenRouter

Usa le API vere (consuma quota) e non salva nulla in memoria. Le domande
coprono i tre modi del prompt piu' una catena sullo stesso argomento, che deve
allungarsi da sola quando si chiede di approfondire.
"""
import logging
import sys
import time

logging.disable(logging.CRITICAL)

from uno import config, providers  # noqa: E402
from uno.llm import apprendimento, groq_client as gc  # noqa: E402

DOMANDE = ["Buongiorno Uno.", "Grazie.",
           "Stasera pensavo di fare la carbonara con la panna, che dici?",
           "Pensavo di raffreddare il PC mettendolo in frigo, che dici?",
           "Uffa, il treno è in ritardo e perdo la coincidenza a Mestre, cosa faccio?",
           "Ho finito The Last of Us parte due, il finale mi ha lasciato malissimo."]
CATENA = ["Perché il pane raffermo diventa duro?", "E perché scaldandolo torna morbido?",
          "Interessante, approfondisci: cosa succede davvero all'amido?"]


def _usa(provider):
    """Instrada tutte le richieste del banco sul provider scelto."""
    if provider == "groq":
        gc._select_provider = lambda _t: (providers.groq, config.GROQ_MODEL, gc._GROQ_EXTRA)
    elif provider == "deepseek":
        if providers.deepseek is None:
            sys.exit("DEEPSEEK_API_KEY mancante nel .env")
        gc._select_provider = lambda _t: (providers.deepseek, config.DEEPSEEK_MODEL, gc._DEEPSEEK_EXTRA)
    elif provider.startswith("openrouter:"):
        if providers.openrouter is None:
            sys.exit("OPENROUTER_API_KEY mancante nel .env")
        modello = provider.split(":", 1)[1]
        # Fornitore piu' rapido e niente ragionamento: per la voce conta la latenza.
        extra = {"provider": {"sort": "latency"}, "reasoning": {"enabled": False}}
        gc._select_provider = lambda _t: (providers.openrouter, modello, extra)
        if modello.startswith("anthropic/"):
            # L'API di Claude non accetta piu' temperature/top_p: li togliamo noi.
            crea = gc._create_completion
            gc._create_completion = lambda **k: crea(**{a: v for a, v in k.items() if a not in ("temperature", "top_p")})


def _dici(domanda):
    """Una domanda: tempo alla prima frase, parole, risposta."""
    t0, primo, parti = time.perf_counter(), None, []
    for frase in gc.query_llm_stream(domanda):
        primo = primo or time.perf_counter() - t0
        parti.append(frase)
    risposta = " ".join(parti)
    print(f"G: {domanda}\nU ({primo or 0:.2f}s, {len(risposta.split())} parole): {risposta}\n")
    return primo or 0


def main():
    """Esegue il banco e stampa la mediana del tempo alla prima frase."""
    provider = sys.argv[1] if len(sys.argv) > 1 else config.LLM_PROVIDER
    apprendimento.registra_turno = lambda *a: None  # il banco non insegna nulla alla memoria
    _usa(provider)
    print(f"===== {provider} =====\n")
    tempi = []
    for q in DOMANDE:
        gc.history.messages[:] = [{"role": "system", "content": config.SYSTEM_PROMPT}]
        tempi.append(_dici(q))
    print("--- catena sullo stesso argomento ---\n")
    gc.history.messages[:] = [{"role": "system", "content": config.SYSTEM_PROMPT}]
    tempi += [_dici(q) for q in CATENA]
    tempi.sort()
    print(f"prima frase: mediana {tempi[len(tempi) // 2]:.2f}s, massimo {tempi[-1]:.2f}s")


if __name__ == "__main__":
    main()
