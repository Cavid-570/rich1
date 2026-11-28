"""orderflow.py - ORDER FLOW PROXY (həcmli 5 dəq şamlardan). Yalniz standart kitabxana.

DÜRÜST XƏBƏRDARLIQ: Əsl order flow (bid/ask footprint, DOM, tape) pulsuz mövcud deyil. Bu modul real fyuçers
HƏCMİ olan OHLCV şamlardan təxmini hesablayır:
  delta     şamın həcmi close-un şam daxilindəki yerinə görə alıcı/satıcıya bölünür (CLV metodu)
  kumulyativ delta və qiymətlə divergensiya
  absorption  yüksək həcm + dar diapazon, yüksək/aşağı yaxınlığında
  həcm profili  POC, Value Area (70 %)
  VWAP  (UTC günün başından)
Bu, real footprint-in əvəzi deyil, yalniz yaxınlaşmadır.
"""
import statistics

DEFAULTS = {"lookback": 288, "profile_bars": 144, "bins": 30, "min_bars": 60, "va_pct": 0.70}


def _clamp(x, a, b):
    return max(a, min(b, x))


def analyze(bars, now, step=300, cfg=None):
    c = dict(DEFAULTS)
    c.update(cfg or {})
    ts = int(now.timestamp())
    cb = [b for b in sorted(bars, key=lambda x: x["t"]) if b["t"] + step <= ts][-c["lookback"]:]
    if len(cb) < c["min_bars"]:
        return {"available": False, "reason": "şam azdır: %d" % len(cb)}
    if sum(b["v"] for b in cb) <= 0:
        return {"available": False, "reason": "həcm datası yoxdur"}

    trs, prev = [], None
    for b in cb:
        tr = b["h"] - b["l"]
        if prev is not None:
            tr = max(tr, abs(b["h"] - prev), abs(b["l"] - prev))
        trs.append(tr)
        prev = b["c"]
    atr = statistics.mean(trs[-14:])

    deltas = []
    for b in cb:
        rng = b["h"] - b["l"]
        deltas.append(b["v"] * (((b["c"] - b["l"]) - (b["h"] - b["c"])) / rng) if rng > 0 else 0.0)

    def cum(n):
        s, tv = sum(deltas[-n:]), sum(b["v"] for b in cb[-n:])
        return s, (s / tv if tv else 0.0)

    d24, p24 = cum(24)
    d96, p96 = cum(96)
    last = cb[-1]
    px_chg24 = last["c"] - cb[-25]["c"] if len(cb) > 24 else 0.0

    signals, score = [], 0.0
    score += _clamp(p24 * 200, -40, 40)
    score += _clamp(p96 * 150, -20, 20)

    div = None
    if px_chg24 > 0.3 * atr and p24 < -0.03:
        div = "bearish"
        score -= 25
        signals.append("Bearish divergensiya: qiymət qalxıb, delta mənfi")
    elif px_chg24 < -0.3 * atr and p24 > 0.03:
        div = "bullish"
        score += 25
        signals.append("Bullish divergensiya: qiymət düşüb, delta müsbət")

    avgv = statistics.mean(b["v"] for b in cb[-21:-1]) or 1
    hi48, lo48 = max(b["h"] for b in cb[-48:]), min(b["l"] for b in cb[-48:])
    absorb = None
    for b in cb[-6:]:
        if b["v"] >= 1.8 * avgv and (b["h"] - b["l"]) <= 0.6 * atr:
            if b["h"] >= hi48 - 0.25 * atr:
                absorb = "bearish"
                score -= 15
                signals.append("Yüksəkdə absorption: yüksək həcm, dar diapazon (alıcılar uduldu)")
                break
            if b["l"] <= lo48 + 0.25 * atr:
                absorb = "bullish"
                score += 15
                signals.append("Aşağıda absorption: yüksək həcm, dar diapazon (satıcılar uduldu)")
                break

    # həcm profili
    pb = cb[-c["profile_bars"]:]
    lo, hi = min(b["l"] for b in pb), max(b["h"] for b in pb)
    nb = int(c["bins"])
    w = (hi - lo) / nb or 1e-9
    vols = [0.0] * nb
    for b in pb:
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        vols[min(nb - 1, int((tp - lo) / w))] += b["v"]
    poc_i = max(range(nb), key=lambda i: vols[i])
    tot, got, a, z = sum(vols), vols[poc_i], poc_i, poc_i
    while got < c["va_pct"] * tot and (a > 0 or z < nb - 1):
        up = vols[z + 1] if z < nb - 1 else -1
        dn = vols[a - 1] if a > 0 else -1
        if up >= dn:
            z += 1
            got += vols[z]
        else:
            a -= 1
            got += vols[a]
    val, vah, poc = lo + a * w, lo + (z + 1) * w, lo + (poc_i + 0.5) * w
    pos = "VA üstündə" if last["c"] > vah else "VA altında" if last["c"] < val else "VA daxilində"
    score += 5 if pos == "VA üstündə" else -5 if pos == "VA altında" else 0

    day0 = ts - ts % 86400
    vb = [b for b in cb if b["t"] >= day0] or cb
    vsum = sum(b["v"] for b in vb)
    vwap = sum(((b["h"] + b["l"] + b["c"]) / 3.0) * b["v"] for b in vb) / vsum
    vpos = "above" if last["c"] > vwap else "below"
    score += 10 if vpos == "above" else -10

    score = int(_clamp(round(score), -100, 100))
    return {"available": True, "last_close": last["c"], "atr": round(atr, 3),
            "delta_24bars": round(d24), "delta_pct_24": round(100 * p24, 1),
            "delta_pct_96": round(100 * p96, 1), "divergence": div, "absorption": absorb,
            "last_vol_x": round(cb[-1]["v"] / avgv, 2),
            "poc": round(poc, 2), "vah": round(vah, 2), "val": round(val, 2), "value_area_pos": pos,
            "vwap": round(vwap, 2), "vs_vwap": vpos,
            "swing_high_48": round(hi48, 2), "swing_low_48": round(lo48, 2),
            "score": score, "signals": signals,
            "note": "Bu order flow PROXY-sidir (OHLCV-dən), real footprint deyil."}
