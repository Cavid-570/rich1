#!/usr/bin/env python3
"""scan_gold.py - XAUUSD / XAGUSD çoxsimvollu, çoxtaymfreymli skaner (trader-scanner/scan.py-dan uyğunlaşdırılıb).

Yalniz standart kitabxana, ŞƏBƏKƏ YOXDUR (şamları və DXY / US10Y-ni sən ötürürsən). Heç nə göndərmir.
Asılılıq: entry_gold.py eyni qovluqda.

Orijinal minlərlə səhmi skan edirdi. Qızılda universe kiçikdir (XAUUSD, XAGUSD), amma hər biri bir neçə
taymfreymdə (məs. M5, M15, H1) yoxlanır və nəticə bal (score) sisteminin xammalıdır:

  Hər taymfreym üçün kontekst:
    trend        EMA20/EMA50: up (close > ema_fast > ema_slow), down (əksi), yoxsa range
    rsi, atr, atr_pct (ATR-in son 100 şam içində faiz sırası = volatillik)
    fvg_buy / fvg_sell   ən yeni doldurulmamış Fair Value Gap (3 şam boşluğu) və qiymət zonadadırmı
    setups       breakout (son N close-un kənarı), reclaim_ema (EMA20-ni geri alma), rsi_reversal
                 (RSI 30/70-dən qayıdış), hər biri buy/sell
    structure    entry_gold-dan: BOS / CHoCH / SWEEP (yalniz TƏZƏ trigger, son bağlanmış şamda)
  MTF: taymfreymlərin çoxluğu eyni trenddədirmi (bias: up / down / mixed)
  Makro: DXY və US10Y trendi, qızıl üçün meyl (adətən tərs əlaqə, amma zəmanət deyil)

Şam yalnız BAĞLANANDAN sonra sayılır (formalaşan şam atılır). Skan "buna bax" siyahısıdır, "al" siyahısı deyil.
MT5 vaxtı: entry_gold.from_mt5(rates, server_offset_hours=...) ilə UTC-yə çevir.
"""

import datetime
import json

from entry_gold import closed_bars, evaluate as entry_evaluate, stop_rule

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
DEFAULTS = {
    "ema_fast": 20, "ema_slow": 50, "rsi_n": 14, "rsi_low": 30, "rsi_high": 70, "atr_n": 14,
    "breakout_n": 20, "min_bars": 60, "fvg_lookback": 40,
    "macro_fast": 10, "macro_slow": 30,        # gündəlik DXY / US10Y üçün
    "entry_cfg": None,                         # entry_gold DEFAULTS üzərinə yazmaq üçün
}
NOTE = "Skan 'buna bax' siyahısıdır, 'al' siyahısı deyil."


class ScanError(Exception):
    pass


# ---------------------------------------------------------------- göstəricilər

def ema(vals, n):
    """EMA, SMA ilə başlayır. İlk n-1 dəyər None."""
    out = [None] * len(vals)
    if len(vals) < n:
        return out
    e = sum(vals[:n]) / float(n)
    out[n - 1] = e
    k = 2.0 / (n + 1)
    for i in range(n, len(vals)):
        e = vals[i] * k + e * (1 - k)
        out[i] = e
    return out


def _rsi_val(ag, al):
    return 100.0 if al == 0 else 100.0 - 100.0 / (1 + ag / al)


def rsi_series(closes, n=14):
    """Wilder RSI (orijinal scan.py ilə eyni riyaziyyat). İlk n dəyər None."""
    out = [None] * len(closes)
    if len(closes) < n + 1:
        return out
    g = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    lo = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    out[n] = _rsi_val(ag, al)
    for i in range(n + 1, len(closes)):
        ag = (ag * (n - 1) + g[i - 1]) / n
        al = (al * (n - 1) + lo[i - 1]) / n
        out[i] = _rsi_val(ag, al)
    return out


def atr_series(bars, n=14):
    """Wilder ATR. İlk n-1 dəyər None."""
    out = [None] * len(bars)
    if len(bars) < n:
        return out
    trs, prev = [], None
    for b in bars:
        tr = b["h"] - b["l"]
        if prev is not None:
            tr = max(tr, abs(b["h"] - prev), abs(b["l"] - prev))
        trs.append(tr)
        prev = b["c"]
    a = sum(trs[:n]) / float(n)
    out[n - 1] = a
    for i in range(n, len(bars)):
        a = (a * (n - 1) + trs[i]) / n
        out[i] = a
    return out


def trend_of(close, ef, es):
    if ef is None or es is None:
        return "range"
    if close > ef > es:
        return "up"
    if close < ef < es:
        return "down"
    return "range"


def fvg(bars, side, lookback=40):
    """Ən yeni tam doldurulmamış Fair Value Gap. buy: bars[i].low > bars[i-2].high; sell: əksi.
    status: open (toxunulmayıb) / tested (zonaya girib, amma tam dolmayıb)."""
    n = len(bars)
    for i in range(n - 1, max(2, n - lookback) - 1, -1):
        a, c = bars[i - 2], bars[i]
        later = bars[i + 1:]
        if side == "buy" and c["l"] > a["h"]:
            lo, hi = a["h"], c["l"]
            if any(b["l"] <= lo for b in later):
                continue                                          # tam dolub
            status = "tested" if any(b["l"] <= hi for b in later) else "open"
        elif side == "sell" and c["h"] < a["l"]:
            lo, hi = c["h"], a["l"]
            if any(b["h"] >= hi for b in later):
                continue
            status = "tested" if any(b["h"] >= lo for b in later) else "open"
        else:
            continue
        last = bars[-1]["c"]
        return {"side": side, "low": lo, "high": hi, "size": round(hi - lo, 5), "status": status,
                "age_bars": n - 1 - i, "in_zone": lo <= last <= hi}
    return None


def basic_setups(closes, ef, rs, c):
    """Yalniz close-lardan (orijinaldakı daily setup ruhunda). Son bağlanmış şam üçün buy/sell."""
    out, last, prev = [], closes[-1], closes[-2]
    N = c["breakout_n"]
    window = closes[-1 - N:-1]
    if last > max(window):
        out.append({"setup": "breakout", "side": "buy", "detail": "close son %d close-un ən yüksəyindən yuxarı" % N})
    if last < min(window):
        out.append({"setup": "breakout", "side": "sell", "detail": "close son %d close-un ən aşağısından aşağı" % N})
    if ef[-1] is not None and ef[-2] is not None:
        if prev < ef[-2] and last > ef[-1]:
            out.append({"setup": "reclaim_ema", "side": "buy", "detail": "EMA%d-ü yuxarı geri aldı" % c["ema_fast"]})
        if prev > ef[-2] and last < ef[-1]:
            out.append({"setup": "reclaim_ema", "side": "sell", "detail": "EMA%d-nin altına düşdü" % c["ema_fast"]})
    if rs[-1] is not None and rs[-2] is not None:
        if rs[-2] < c["rsi_low"] and last > prev:
            out.append({"setup": "rsi_reversal", "side": "buy", "detail": "RSI %.1f (<%d) idi, close yuxarı" % (rs[-2], c["rsi_low"])})
        if rs[-2] > c["rsi_high"] and last < prev:
            out.append({"setup": "rsi_reversal", "side": "sell", "detail": "RSI %.1f (>%d) idi, close aşağı" % (rs[-2], c["rsi_high"])})
    return out


# ---------------------------------------------------------------- skan

def scan_tf(bars, step, now, cfg=None):
    """Bir simvol, bir taymfreym. now = timezone-aware datetime."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    cb = closed_bars(bars, now, step)
    if len(cb) < c["min_bars"]:
        return {"status": "no-data", "reason": "bağlanmış şam azdır: %d, lazım %d" % (len(cb), c["min_bars"])}
    closes = [b["c"] for b in cb]
    ef, es = ema(closes, c["ema_fast"]), ema(closes, c["ema_slow"])
    rs, at = rsi_series(closes, c["rsi_n"]), atr_series(cb, c["atr_n"])
    recent = [a for a in at[-100:] if a is not None]
    atr_pct = round(100.0 * sum(1 for a in recent if a <= at[-1]) / len(recent), 1) if recent else None
    structure = []
    for setup in ("bos", "sweep"):
        for side in ("buy", "sell"):
            r = entry_evaluate(bars, now, setup, side, step, cfg=c.get("entry_cfg"))
            if r["status"] == "triggered":
                t = r["trigger"]
                structure.append({"setup": setup, "side": side, "type": t["type"], "level": t["level"],
                                  "price": t["price"], "sl_rule": stop_rule(r), "volume_x": t.get("volume_x")})
    last = cb[-1]
    return {"status": "ok", "close": last["c"], "close_ts": last["t"] + step,
            "trend": trend_of(last["c"], ef[-1], es[-1]),
            "ema_fast": round(ef[-1], 3), "ema_slow": round(es[-1], 3),
            "rsi": round(rs[-1], 1) if rs[-1] is not None else None,
            "atr": round(at[-1], 3), "atr_pct": atr_pct,
            "fvg_buy": fvg(cb, "buy", c["fvg_lookback"]), "fvg_sell": fvg(cb, "sell", c["fvg_lookback"]),
            "setups": basic_setups(closes, ef, rs, c), "structure": structure}


def mtf_bias(tf_ctx):
    """Taymfreymlərin ciddi çoxluğu eyni trenddədirsə bias up/down, yoxsa mixed."""
    ok = [x["trend"] for x in tf_ctx.values() if x.get("status") == "ok"]
    up, down = ok.count("up"), ok.count("down")
    need = len(ok) // 2 + 1
    bias = "up" if ok and up >= need else "down" if ok and down >= need else "mixed"
    return {"up": up, "down": down, "range": ok.count("range"), "tfs": len(ok), "bias": bias}


def scan_symbol(symbol, bars_by_tf, now, cfg=None):
    tfs = {}
    for tf, bars in bars_by_tf.items():
        if tf not in TF_SECONDS:
            raise ScanError("naməlum taymfreym %r %s" % (tf, list(TF_SECONDS)))
        tfs[tf] = scan_tf(bars, TF_SECONDS[tf], now, cfg)
    return {"symbol": symbol.upper(), "tfs": tfs, "mtf": mtf_bias(tfs)}


def _closes(series):
    return [float(b["c"]) if isinstance(b, dict) else float(b) for b in series]


def macro_trend(series, fast=10, slow=30):
    closes = _closes(series)
    if len(closes) < slow:
        return {"trend": None, "reason": "data azdır: %d, lazım %d" % (len(closes), slow)}
    ef, es = ema(closes, fast)[-1], ema(closes, slow)[-1]
    return {"trend": "up" if ef > es else "down" if ef < es else "flat",
            "strength_pct": round(100.0 * (ef - es) / es, 3), "last": closes[-1]}


def macro_context(dxy=None, us10y=None, cfg=None):
    """DXY və US10Y (gündəlik close siyahısı və ya şamlar). Qızıl üçün meyl: heuristikadır, qayda deyil."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    d = macro_trend(dxy, c["macro_fast"], c["macro_slow"]) if dxy else {"trend": None, "reason": "verilməyib"}
    y = macro_trend(us10y, c["macro_fast"], c["macro_slow"]) if us10y else {"trend": None, "reason": "verilməyib"}
    t = (d["trend"], y["trend"])
    gold = "bullish" if t == ("down", "down") else "bearish" if t == ("up", "up") else "mixed"
    if None in t:
        gold = "unknown"
    return {"dxy": d, "us10y": y, "gold_bias": gold,
            "note": "Qızıl adətən dollara və reallaşan gəlirlərə tərs reaksiya verir, amma bu qayda deyil."}


def scan(data, now, cfg=None, macro=None):
    """data = {"XAUUSD": {"M5": bars, "M15": bars, "H1": bars}, ...}. Qaytarır watchlist sənədi."""
    symbols = {s.upper(): scan_symbol(s, tfs, now, cfg) for s, tfs in data.items()}
    hits = []
    for sym, ctx in symbols.items():
        for tf, x in ctx["tfs"].items():
            if x.get("status") != "ok":
                continue
            for s in x["setups"]:
                hits.append({"symbol": sym, "tf": tf, "side": s["side"], "setup": s["setup"], "detail": s["detail"]})
            for s in x["structure"]:
                hits.append({"symbol": sym, "tf": tf, "side": s["side"], "setup": s["setup"], "type": s["type"],
                             "price": s["price"], "sl_rule": s["sl_rule"]})
    hits.sort(key=lambda h: (h["symbol"], -TF_SECONDS[h["tf"]], h["setup"]))
    doc = {"as_of": now.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "symbols": symbols, "hits": hits, "note": NOTE}
    if macro is not None:
        doc["macro"] = macro
    return doc


def describe(doc):
    out = ["Skan %s" % doc["as_of"]]
    m = doc.get("macro")
    if m:
        out.append("Makro: DXY %s, US10Y %s, qızıl üçün meyl: %s" % (m["dxy"]["trend"], m["us10y"]["trend"], m["gold_bias"]))
    for sym, ctx in doc["symbols"].items():
        mt = ctx["mtf"]
        out.append("%s: MTF %s (%d yuxarı, %d aşağı, %d range / %d tf)" % (sym, mt["bias"], mt["up"], mt["down"],
                                                                         mt["range"], mt["tfs"]))
        for tf, x in ctx["tfs"].items():
            if x.get("status") != "ok":
                out.append("  %-4s %s" % (tf, x.get("reason")))
                continue
            out.append("  %-4s trend %-5s RSI %-5s ATR %.2f (%s%% pct)  close %.2f" % (
                tf, x["trend"], x["rsi"], x["atr"], x["atr_pct"], x["close"]))
    out.append("%d hit%s:" % (len(doc["hits"]), "" if len(doc["hits"]) == 1 else "s") if doc["hits"] else "Hit yoxdur.")
    for h in doc["hits"]:
        out.append("  %s %-3s %-4s %-12s %s" % (h["symbol"], h["tf"], h["side"], h["setup"], h.get("type") or h.get("detail", "")))
    out.append(doc["note"])
    return out


def write_json(path, doc):
    import os
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, default=str)
        fh.write("\n")
    os.replace(tmp, path)
