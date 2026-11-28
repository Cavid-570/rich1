#!/usr/bin/env python3
"""exit_gold.py - XAUUSD / XAGUSD üçün SL və TP planlayıcısı (trader-exit/exit.py-dan uyğunlaşdırılıb).

Yalniz standart kitabxana, ŞƏBƏKƏ YOXDUR (Yahoo əvəzinə şamları MT5-dən sən ötürürsən).
Orijinal yalniz long idi, bu versiya həm buy, həm sell planlayır. Heç nə göndərmir.

SL qaydaları (stop):
  swing:X    struktur səviyyəsi X (buy üçün son swing low, sell üçün swing high; BOS/CHoCH-dən),
             bufer qədər kənarda: buy = X - bufer, sell = X + bufer
  sweep:X    likvidlik sweep-in ucu X (eyni məntiq, bufer ilə)
  atr:K      girişdən K * ATR(14) məsafədə (şamlar bars=... ilə verilir)
  dist:X     girişdən X dollar məsafədə
  price:X    sənin qiymətin

TP qaydaları (target):
  2R (default), 1R, 1.5R ...   giriş ± R * risk
  price:X                      sənin qiymətin (məs. növbəti likvidlik səviyyəsi)

SL buy üçün AŞAĞI, sell üçün YUXARI yuvarlaqlanır (girişdən uzağa), TP yarım-yuxarı.
İmtina (səbəblə): SL və ya TP səhv tərəfdədir, SL çox yaxındır (spread-in içində), ATR üçün şam azdır.

Çıxış plan dict-i birbaşa size_gold.size_trade və risk_gold.check_signal-a verilə bilər:
  plan = {"symbol", "side", "entry", "sl", "tp", ...}

MT5 şamlarını çevirmək: bars = [{"h": r["high"], "l": r["low"], "c": r["close"]} for r in rates]
"""

import datetime
import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

DEFAULTS = {
    "digits": {"XAUUSD": 2, "XAGUSD": 3},                  # brokerin qiymət rəqəmləri
    "min_rr": 2.0,                                          # yalniz xəbərdarlıq edir, risk_gold tətbiq edir
    "min_sl_distance": {"XAUUSD": 3.0, "XAGUSD": 0.15},     # bundan yaxın SL spread-də itir
    "min_sl_spreads": 3,                                    # SL məsafəsi ən az 3 x spread olsun
    "swing_buffer": {"XAUUSD": 0.50, "XAGUSD": 0.03},       # SL-i strukturdan bu qədər kənara qoy
    "atr_bars": 14,
    "flat_by_utc": None,                                    # məs. "16:30": bundan sonra yeni plan yoxdur
}
NOTE = "SL zəmanət deyil: gap və ya sürətli bazarda SL-dən pis qiymətdə dola bilər."


class PlanError(Exception):
    pass


def D(x, what="ədəd"):
    try:
        if isinstance(x, float):
            return Decimal(repr(x))
        return Decimal(str(x).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        raise PlanError("%s ədəd deyil: %r" % (what, x))


def _quantum(digits):
    return Decimal(1).scaleb(-int(digits))


def _hlc(b):
    h = b.get("h", b.get("high"))
    l = b.get("l", b.get("low"))
    c = b.get("c", b.get("close"))
    return float(h), float(l), float(c)


def atr_of(bars, n=14):
    """Son n şamın orta true range-i (azdırsa hamısı). İlk şam öz high-low-unu işlədir."""
    trs, prev = [], None
    for b in bars:
        h, l, c = _hlc(b)
        tr = h - l
        if prev is not None:
            tr = max(tr, abs(h - prev), abs(l - prev))
        trs.append(tr)
        prev = c
    use = trs[-n:]
    return sum(use) / len(use), len(use)


def parse_stop(text):
    m = re.match(r"^(swing|sweep|atr|dist|price):\s*([0-9]*\.?[0-9]+)$", str(text).strip().lower())
    if not m:
        raise PlanError("stop: swing:X, sweep:X, atr:K, dist:X və ya price:X olmalıdır (gəldi %r)" % text)
    val = D(m.group(2), "stop")
    if val <= 0:
        raise PlanError("stop: 0-dan böyük ədəd lazımdır")
    return m.group(1), val


def parse_target(text):
    t = str(text).strip()
    m = re.match(r"^([0-9]*\.?[0-9]+)\s*[Rr]$", t)
    if m:
        r = D(m.group(1), "target")
        if r <= 0:
            raise PlanError("target: R 0-dan böyük olmalıdır, məs. 2R")
        return "r", r
    m = re.match(r"^price:\s*([0-9]*\.?[0-9]+)$", t.lower())
    if m:
        return "price", D(m.group(1), "target")
    raise PlanError("target: 2R, 1R, 1.5R ... və ya price:X olmalıdır (gəldi %r)" % text)


def plan_exit(symbol, side, entry, stop="atr:1.5", target="2R", bars=None, cfg=None, spread=None, now=None):
    """Qaytarır (plan, warnings). Səbəbli PlanError atır."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    sym = str(symbol).strip().upper()
    side = str(side).strip().lower()
    if sym not in c["digits"]:
        raise PlanError("%r üçün digits yoxdur %s" % (sym, list(c["digits"])))
    if side not in ("buy", "sell"):
        raise PlanError("side buy və ya sell olmalıdır, gəldi %r" % side)
    long = side == "buy"
    q = _quantum(c["digits"][sym])
    e = D(entry, "entry").quantize(q, ROUND_HALF_UP)
    if e <= 0:
        raise PlanError("giriş qiyməti 0-dan böyük olmalıdır")

    rule, param = parse_stop(stop)
    if rule in ("swing", "sweep"):
        buf = D(c["swing_buffer"][sym])
        raw = param - buf if long else param + buf
        what = "swing" if rule == "swing" else "likvidlik sweep ucu"
        label = "%s %s %s %s bufer" % (what, param, "altında" if long else "üstündə", buf)
    elif rule == "atr":
        if not bars or len(bars) < 3:
            raise PlanError("atr SL üçün ən az 3 şam lazımdır (bars=...)")
        atr, n = atr_of(bars, int(c["atr_bars"]))
        a = D(round(atr, 6))
        raw = e - param * a if long else e + param * a
        label = "%s x ATR(%d) = %s" % (param.normalize(), n, a.quantize(Decimal("0.0001")))
    elif rule == "dist":
        raw = e - param if long else e + param
        label = "girişdən %s dollar" % param.normalize()
    else:
        raw, label = param, "sənin qiymətin"

    sl = raw.quantize(q, ROUND_FLOOR if long else ROUND_CEILING)
    if (long and sl >= e) or (not long and sl <= e):
        raise PlanError("SL %s (%s) girişin (%s) %s olmalıdır (%s üçün)"
                        % (sl, label, e, "altında" if long else "üstündə", side))
    if sl <= 0:
        raise PlanError("SL %s çıxdı: 0-dan böyük SL seç" % sl)
    risk = abs(e - sl)
    min_d = D(c["min_sl_distance"][sym])
    if spread is not None:
        min_d = max(min_d, D(spread, "spread") * D(c["min_sl_spreads"]))
    if risk < min_d:
        raise PlanError("SL məsafəsi %s minimum %s-dən yaxındır (spread-in içində itər). Genişləndir." % (risk, min_d))

    trule, tparam = parse_target(target)
    if trule == "r":
        tp = (e + tparam * risk if long else e - tparam * risk).quantize(q, ROUND_HALF_UP)
        tlabel = "%sR (%s dəfə risk)" % (tparam.normalize(), tparam.normalize())
    else:
        tp = tparam.quantize(q, ROUND_HALF_UP)
        tlabel = "sənin qiymətin"
    if (long and tp <= e) or (not long and tp >= e):
        raise PlanError("TP %s girişin (%s) %s olmalıdır" % (tp, e, "üstündə" if long else "altında"))
    rr = (abs(tp - e) / risk).quantize(Decimal("0.01"), ROUND_HALF_UP)
    if trule == "price":
        tlabel = "sənin qiymətin (%sR)" % rr

    warnings = []
    if c.get("min_rr") is not None and rr < D(c["min_rr"]):
        warnings.append("RR %s config-dəki min_rr %s-dən aşağıdır: risk_gold bunu bloklayacaq." % (rr, c["min_rr"]))
    flat = c.get("flat_by_utc")
    if flat and now is not None:
        h, m = str(flat).split(":")
        if now.time() >= datetime.time(int(h), int(m)):
            raise PlanError("vaxt %s UTC-dən keçib: yeni plan yoxdur" % flat)

    plan = {"symbol": sym, "side": side, "entry": float(e), "sl": float(sl), "tp": float(tp),
            "risk_distance": float(risk), "rr": float(rr), "sl_rule": rule, "sl_label": label,
            "tp_label": tlabel, "flat_by_utc": flat, "note": NOTE}
    return plan, warnings


def describe(plan):
    out = ["Çıxış planı: %s %s" % (plan["symbol"], plan["side"]),
           "  Giriş        %.2f" % plan["entry"],
           "  SL           %.2f  %s" % (plan["sl"], plan["sl_label"]),
           "  TP           %.2f  %s" % (plan["tp"], plan["tp_label"]),
           "  Risk məsafəsi %.2f, RR %.2f" % (plan["risk_distance"], plan["rr"])]
    if plan.get("flat_by_utc"):
        out.append("  Bitmə        %s UTC" % plan["flat_by_utc"])
    out.append("SL girişdən ƏVVƏL təyin olunur. SL-i heç vaxt uzağa çəkmə.")
    out.append(plan["note"])
    return out


if __name__ == "__main__":
    # Demo (nümunə qiymətlər)
    p, w = plan_exit("XAUUSD", "buy", 4000.0, "swing:3990.0", "2R")
    print("\n".join(describe(p)), *w, sep="\n")
    print()
    bars = [{"h": 4000 + i * 0.2 + 1.2, "l": 4000 + i * 0.2 - 1.2, "c": 4000 + i * 0.2} for i in range(15)]
    p, w = plan_exit("XAUUSD", "sell", 4003.0, "atr:2", "2R", bars)
    print("\n".join(describe(p)), *w, sep="\n")
