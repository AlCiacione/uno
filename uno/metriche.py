"""Riepilogo CLI delle metriche (metriche.jsonl) e dei consumi/costi giornalieri (consumi.json)."""
import argparse
from datetime import datetime
import json
import os
import sys

from . import config, costi


def _percentile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 3)


def carica_eventi(path: str | None = None, giorno: str | None = None) -> list[dict]:
    """Carica le righe JSONL valide da metriche.jsonl, opzionalmente filtrate per YYYY-MM-DD."""
    target = path or config.LOG_FILE_METRICHE
    if not os.path.exists(target):
        return []
    eventi: list[dict] = []
    with open(target, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if giorno:
                ts = ev.get("t")
                if not isinstance(ts, (int, float)):
                    continue
                if datetime.fromtimestamp(ts).strftime("%Y-%m-%d") != giorno:
                    continue
            eventi.append(ev)
    return eventi


def riepilogo(eventi: list[dict]) -> dict:
    """Calcola statistiche aggregate da una lista di eventi JSONL."""
    lat_no_tool: list[float] = []
    lat_con_tool: list[float] = []
    barge_tot = barge_veri = barge_falsi = 0
    ww_tot = ww_vere = 0
    aec_err = 0
    annunci: dict[str, dict[str, int]] = {}
    live_tokens = 0
    live_sessioni = 0
    turni = 0

    for ev in eventi:
        tipo = ev.get("tipo")
        if tipo == "turno":
            turni += 1
            lat = ev.get("fine_parlato_a_primo_audio")
            if isinstance(lat, (int, float)) and lat >= 0:
                if ev.get("tool"):
                    lat_con_tool.append(float(lat))
                else:
                    lat_no_tool.append(float(lat))
        elif tipo == "barge_in":
            barge_tot += 1
            if ev.get("vero") is True:
                barge_veri += 1
            elif ev.get("vero") is False:
                barge_falsi += 1
        elif tipo == "wakeword":
            ww_tot += 1
            if ev.get("seguito_da_parlato") is True:
                ww_vere += 1
        elif tipo == "aec_errore":
            aec_err += 1
        elif tipo == "annuncio":
            fonte = str(ev.get("fonte") or "altro")
            bucket = annunci.setdefault(fonte, {"detti": 0, "rimandati": 0, "scaduti": 0})
            if ev.get("scaduto"):
                bucket["scaduti"] += 1
            elif ev.get("consegna") in ("coda", "suono"):
                bucket["rimandati"] += 1
            else:
                bucket["detti"] += 1
        elif tipo == "live_sessione":
            live_sessioni += 1
            tok = ev.get("token_totali")
            if isinstance(tok, (int, float)):
                live_tokens += int(tok)

    return {
        "turni": turni,
        "latenza_senza_tool_p50": _percentile(lat_no_tool, 50),
        "latenza_senza_tool_p95": _percentile(lat_no_tool, 95),
        "latenza_con_tool_p50": _percentile(lat_con_tool, 50),
        "latenza_con_tool_p95": _percentile(lat_con_tool, 95),
        "barge_in_tot": barge_tot,
        "barge_in_veri": barge_veri,
        "barge_in_falsi": barge_falsi,
        "wakeword_tot": ww_tot,
        "wakeword_vere": ww_vere,
        "aec_errori": aec_err,
        "annunci": annunci,
        "live_sessioni": live_sessioni,
        "live_token_totali": live_tokens,
    }


def formatta_riepilogo(dati: dict) -> str:
    def _fmt(v):
        return f"{v:.2f}s" if isinstance(v, (int, float)) else "n/d"

    righe = [
        f"Turni: {dati['turni']}",
        f"Latenza (senza tool): p50={_fmt(dati['latenza_senza_tool_p50'])} p95={_fmt(dati['latenza_senza_tool_p95'])}",
        f"Latenza (con tool):   p50={_fmt(dati['latenza_con_tool_p50'])} p95={_fmt(dati['latenza_con_tool_p95'])}",
        f"Barge-in: {dati['barge_in_tot']} (veri={dati['barge_in_veri']}, falsi={dati['barge_in_falsi']})",
        f"Wake-word: {dati['wakeword_tot']} (seguite da parlato={dati['wakeword_vere']})",
        f"Errori AEC: {dati['aec_errori']}",
        f"Sessioni Live: {dati['live_sessioni']} (token totali={dati['live_token_totali']})",
    ]
    if dati["annunci"]:
        righe.append("Annunci per fonte:")
        for fonte, cnt in sorted(dati["annunci"].items()):
            righe.append(
                f"  - {fonte}: detti={cnt['detti']}, rimandati={cnt['rimandati']}, scaduti={cnt['scaduti']}"
            )
    return "\n".join(righe)


def formatta_costi(giorni: int = 30) -> str:
    storico = costi.leggi_consumi(giorni=giorni)
    if not storico:
        return "Nessun consumo registrato."
    prezzi = getattr(config, "PREZZI_UNITARI", {}) or {}
    righe = []
    totale_euro = 0.0
    for giorno, voci in storico.items():
        parti = [f"{k}={v}" for k, v in sorted(voci.items())]
        stima = sum(float(v) * float(prezzi.get(k, 0.0) or 0.0) for k, v in voci.items())
        totale_euro += stima
        extra = f" (~{stima:.3f})" if stima > 0 else ""
        righe.append(f"{giorno}: {', '.join(parti)}{extra}")
    if totale_euro > 0:
        righe.append(f"Totale stimato ({len(storico)}g): {totale_euro:.3f}")
    return "\n".join(righe)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Riepilogo metriche e consumi di UNO 3.0")
    parser.add_argument("--giorno", help="Filtra eventi per data locale AAAA-MM-GG")
    parser.add_argument("--costi", action="store_true", help="Mostra i consumi degli ultimi 30 giorni")
    args = parser.parse_args(argv)

    if args.costi:
        print(formatta_costi(30))
        return 0
    eventi = carica_eventi(giorno=args.giorno)
    print(formatta_riepilogo(riepilogo(eventi)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
