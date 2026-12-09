"""Valutazione del tool calling di Gemini Live: frasi tipiche -> tool e argomenti attesi.

Per ogni caso apre una sessione Live nuova con la stessa configurazione di UNO
(system prompt, memoria, dichiarazioni dei tool, thinking, temperatura), manda
la frase come testo e registra le chiamate del PRIMO giro di tool, senza
eseguirle. Poi le confronta con quelle attese in valuta_tools_casi.json.

Uso:
  uv run python -m uno.valuta_tools                  # tutti i casi, una volta
  uv run python -m uno.valuta_tools --ripeti 3       # misura anche la variabilita'
  uv run python -m uno.valuta_tools --solo prom_     # solo i casi il cui id inizia cosi'
  uv run python -m uno.valuta_tools --confronta uno/logs/valuta_tools/<file>.json
  uv run python -m uno.valuta_tools --verifica       # controlla i casi contro gli schemi, offline

Costa token Live (non conteggiati nei tetti di costi.py): circa una sessione per caso e ripetizione."""
import argparse
import asyncio
from datetime import datetime
import itertools
import json
import os
import re
import sys
import time

from . import config

CASI_PATH = os.path.join(os.path.dirname(__file__), "valuta_tools_casi.json")
RISULTATI_DIR = os.path.join(config.LOG_DIR, "valuta_tools")
_ATTESA_MAX = 40.0      # oltre, il caso e' un timeout
_FINESTRA_GRUPPO = 1.5  # dopo la prima tool call, quanto aspettare quelle parallele


# --- Confronto (puro, testato offline) ---------------------------------------

def carica_casi(path: str = CASI_PATH) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)["casi"]


def _testo(v) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def valore_ok(atteso, reale) -> bool:
    """True se il valore reale di un argomento soddisfa il matcher atteso."""
    if isinstance(atteso, dict):
        if atteso.get("assente"):
            return reale in (None, "", [], {})
        if reale is None:
            return False
        if "contiene" in atteso:
            return atteso["contiene"].lower() in _testo(reale).lower()
        if "regex" in atteso:
            return re.search(atteso["regex"], _testo(reale).strip(), re.IGNORECASE) is not None
        if "uno_di" in atteso:
            return _testo(reale).strip().lower() in [str(x).lower() for x in atteso["uno_di"]]
        if "numero" in atteso:
            try:
                n = float(str(reale).replace(",", ".").strip())
            except ValueError:
                return False
            return abs(n - float(atteso["numero"])) <= float(atteso.get("tolleranza", 1e-6))
        raise ValueError(f"matcher sconosciuto: {atteso}")
    return reale is not None and _testo(reale).strip().lower() == str(atteso).strip().lower()


def chiamata_ok(attesa: dict, reale: dict) -> bool:
    tool = attesa["tool"]
    nomi = tool if isinstance(tool, list) else [tool]
    if reale["tool"] not in nomi:
        return False
    args = reale.get("args") or {}
    return all(valore_ok(m, args.get(k)) for k, m in (attesa.get("args") or {}).items())


def valuta(caso: dict, chiamate: list[dict]) -> tuple[bool, str]:
    """(superato, motivo). Ogni chiamata attesa va abbinata a una reale diversa."""
    attese = caso["atteso"]
    if not attese:
        return (not chiamate, "" if not chiamate else "tool chiamato ma non serviva")
    if len(chiamate) < len(attese):
        return False, "nessun tool chiamato" if not chiamate else "mancano chiamate"
    for scelta in itertools.permutations(chiamate, len(attese)):
        if all(chiamata_ok(a, r) for a, r in zip(attese, scelta)):
            if len(chiamate) > len(attese) and not caso.get("extra_ok"):
                return False, "chiamate in piu'"
            return True, ""
    nomi_attesi = {n for a in attese for n in (a["tool"] if isinstance(a["tool"], list) else [a["tool"]])}
    if not any(c["tool"] in nomi_attesi for c in chiamate):
        return False, "tool sbagliato"
    return False, "argomenti sbagliati"


def verifica_casi(casi: list[dict], dichiarazioni: list[dict]) -> list[str]:
    """Errori nei casi rispetto agli schemi: tool, argomenti o valori enum inesistenti."""
    schemi = {d["name"]: d.get("parameters", {}).get("properties", {}) for d in dichiarazioni}
    errori, visti = [], set()
    for c in casi:
        cid = c.get("id", "?")
        if cid in visti:
            errori.append(f"{cid}: id duplicato")
        visti.add(cid)
        for a in c["atteso"]:
            nomi = a["tool"] if isinstance(a["tool"], list) else [a["tool"]]
            for nome in nomi:
                if nome not in schemi:
                    errori.append(f"{cid}: tool '{nome}' inesistente")
                    continue
                for k, m in (a.get("args") or {}).items():
                    if k not in schemi[nome]:
                        errori.append(f"{cid}: argomento '{k}' inesistente in {nome}")
                        continue
                    enum = schemi[nome][k].get("enum")
                    valori = m.get("uno_di", []) if isinstance(m, dict) else [m]
                    for v in valori:
                        if enum and v not in enum:
                            errori.append(f"{cid}: '{v}' non e' nell'enum di {nome}.{k}")
    return errori


# --- Esecuzione su Live -------------------------------------------------------

def _dichiarazioni() -> list[dict]:
    from .llm import live
    return live._config(None)["tools"][0]["function_declarations"]


async def _esegui_caso(client, cfg, caso, quando) -> dict:
    from google.genai import types  # noqa: F401  (carica i tipi usati dalla sessione)
    t0 = time.perf_counter()
    chiamate: list[dict] = []
    token = 0
    primo = asyncio.Event()
    async with client.aio.live.connect(model=config.LIVE_MODEL, config=cfg) as s:
        turni = [{"role": "user" if t["ruolo"] == "utente" else "model", "parts": [{"text": t["testo"]}]}
                 for t in caso.get("contesto", [])]
        if turni:
            await s.send_client_content(turns=turni, turn_complete=False)
        await s.send_client_content(
            turns=[{"role": "user", "parts": [{"text": f"{caso['frase']}\n{quando}"}]}], turn_complete=True)

        async def _raccogli():
            nonlocal token
            fine = False
            while not fine:
                async for r in s.receive():
                    um = getattr(r, "usage_metadata", None)
                    tot = getattr(um, "total_token_count", None) if um is not None else None
                    if isinstance(tot, int):
                        token = max(token, tot)
                    if r.tool_call:
                        chiamate.extend({"tool": fc.name, "args": dict(fc.args or {})}
                                        for fc in r.tool_call.function_calls)
                        primo.set()
                    sc = r.server_content
                    if sc and sc.turn_complete:
                        fine = True
                await asyncio.sleep(0)

        rac = asyncio.create_task(_raccogli())
        pri = asyncio.create_task(primo.wait())
        try:
            done, _ = await asyncio.wait({rac, pri}, timeout=_ATTESA_MAX, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                return {"chiamate": chiamate, "errore": "timeout", "token": token,
                        "durata": round(time.perf_counter() - t0, 2)}
            if rac not in done:
                await asyncio.wait({rac}, timeout=_FINESTRA_GRUPPO)
            if rac.done() and rac.exception():
                raise rac.exception()
        finally:
            rac.cancel()
            pri.cancel()
    return {"chiamate": chiamate, "errore": None, "token": token, "durata": round(time.perf_counter() - t0, 2)}


async def _esegui_tutti(casi, ripeti, paralleli) -> list[dict]:
    from google import genai
    from .llm import live
    client = genai.Client(api_key=config.GEMINI_API_KEY, http_options={"api_version": "v1beta"})
    cfg = live._config(None)
    quando = live._quando()
    sem = asyncio.Semaphore(paralleli)
    fatti = 0
    totale = len(casi) * ripeti

    async def _uno(caso, giro):
        nonlocal fatti
        async with sem:
            for tentativo in range(4):  # quota al minuto / server occupato: si aspetta e si riprova
                try:
                    out = await _esegui_caso(client, cfg, caso, quando)
                    break
                except Exception as e:
                    out = {"chiamate": [], "errore": f"{type(e).__name__}: {str(e)[:80]}", "token": 0, "durata": 0.0}
                    if live.classifica_errore(e) not in ("quota", "server", "rete") or tentativo == 3:
                        break
                    await asyncio.sleep(20 * (tentativo + 1))
        ok, motivo = (False, out["errore"]) if out["errore"] else valuta(caso, out["chiamate"])
        fatti += 1
        esito = "ERR" if out["errore"] else ("OK " if ok else "NO ")
        print(f"  [{fatti}/{totale}] {esito} {caso['id']}" + (f"  ({motivo})" if motivo else ""),
              flush=True)
        return {"id": caso["id"], "giro": giro, "ok": ok, "motivo": motivo, **out}

    return await asyncio.gather(*(_uno(c, g) for g in range(ripeti) for c in casi))


# --- Report ------------------------------------------------------------------

def _tool_principale(caso) -> str:
    if not caso["atteso"]:
        return "(nessuno)"
    t = caso["atteso"][0]["tool"]
    return t if isinstance(t, str) else "/".join(t)


def riepiloga(casi, risultati) -> dict:
    per_caso: dict[str, list[dict]] = {}
    for r in risultati:
        if not r["errore"]:  # errori di rete/quota: non dicono nulla sul tool calling
            per_caso.setdefault(r["id"], []).append(r)
    righe = {}
    for c in casi:
        rs = per_caso.get(c["id"], [])
        if rs:
            righe[c["id"]] = {"tool": _tool_principale(c), "superati": sum(r["ok"] for r in rs), "giri": len(rs)}
    return righe


def stampa_report(casi, risultati, righe):
    per_id = {c["id"]: c for c in casi}
    errati = [r for r in risultati if r["errore"]]
    risultati = [r for r in risultati if not r["errore"]]
    falliti = [r for r in risultati if not r["ok"]]
    if falliti:
        print("\nFALLITI")
        for r in falliti:
            c = per_id[r["id"]]
            reali = ", ".join(f"{x['tool']}({json.dumps(x['args'], ensure_ascii=False)})" for x in r["chiamate"]) or "-"
            print(f"- {r['id']} [{r['motivo']}]\n    frase:  {c['frase']}\n"
                  f"    atteso: {json.dumps(c['atteso'], ensure_ascii=False)}\n    reale:  {reali}")
    per_tool: dict[str, list[int]] = {}
    for riga in righe.values():
        acc = per_tool.setdefault(riga["tool"], [0, 0])
        acc[0] += riga["superati"]
        acc[1] += riga["giri"]
    print("\nPER TOOL")
    for tool, (ok, tot) in sorted(per_tool.items(), key=lambda kv: kv[1][0] / kv[1][1]):
        print(f"  {tool:28} {ok}/{tot}")
    instabili = [i for i, r in righe.items() if 0 < r["superati"] < r["giri"]]
    if instabili:
        print("\nINSTABILI (a volte si', a volte no): " + ", ".join(instabili))
    ok = sum(r["ok"] for r in risultati)
    token = sum(r["token"] for r in risultati)
    print(f"\nTOTALE {ok}/{len(risultati)} ({100 * ok / max(1, len(risultati)):.0f}%)  token ~{token}")
    if errati:
        print(f"NON VALUTATI per errore ({len(errati)}, esclusi dal totale): "
              + ", ".join(f"{r['id']} [{r['errore']}]" for r in errati))


def confronta(righe, path_prima):
    with open(path_prima, encoding="utf-8") as f:
        prima = json.load(f)["riepilogo"]
    print(f"\nCONFRONTO con {os.path.basename(path_prima)}")
    cambiati = 0
    for cid, r in righe.items():
        p = prima.get(cid)
        if p is None:
            continue
        a, b = p["superati"] / p["giri"], r["superati"] / r["giri"]
        if a != b:
            cambiati += 1
            print(f"  {'MEGLIO ' if b > a else 'PEGGIO '} {cid}: {p['superati']}/{p['giri']} -> {r['superati']}/{r['giri']}")
    if not cambiati:
        print("  nessun caso cambiato")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ripeti", type=int, default=1, help="giri per caso (temperatura > 0: varia)")
    ap.add_argument("--paralleli", type=int, default=3, help="sessioni Live contemporanee")
    ap.add_argument("--solo", default="", help="prefissi di id separati da virgola")
    ap.add_argument("--confronta", default="", help="file di risultati precedente")
    ap.add_argument("--verifica", action="store_true", help="solo controllo offline dei casi")
    a = ap.parse_args(argv)

    casi = carica_casi()
    errori = verifica_casi(casi, _dichiarazioni())
    if errori:
        print("Casi non coerenti con gli schemi dei tool:\n  " + "\n  ".join(errori))
        return 1
    if a.verifica:
        print(f"{len(casi)} casi coerenti con gli schemi.")
        return 0
    if a.solo:
        prefissi = tuple(p.strip() for p in a.solo.split(",") if p.strip())
        casi = [c for c in casi if c["id"].startswith(prefissi)]
    if not casi:
        print("Nessun caso selezionato.")
        return 1
    if not config.GEMINI_API_KEY:
        print("GEMINI_API_KEY mancante.")
        return 1

    print(f"{len(casi)} casi x {a.ripeti} su {config.LIVE_MODEL} (thinking={config.LIVE_THINKING}, "
          f"temperatura={config.LIVE_TEMPERATURE})")
    risultati = asyncio.run(_esegui_tutti(casi, max(1, a.ripeti), max(1, a.paralleli)))
    righe = riepiloga(casi, risultati)
    stampa_report(casi, risultati, righe)

    os.makedirs(RISULTATI_DIR, exist_ok=True)
    out = os.path.join(RISULTATI_DIR, f"{datetime.now():%Y%m%d-%H%M%S}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"modello": config.LIVE_MODEL, "thinking": config.LIVE_THINKING,
                   "temperatura": config.LIVE_TEMPERATURE, "riepilogo": righe, "risultati": risultati},
                  f, ensure_ascii=False, indent=1)
    print(f"Risultati salvati in {out}")
    if a.confronta:
        confronta(righe, a.confronta)
    return 0


if __name__ == "__main__":
    sys.exit(main())
