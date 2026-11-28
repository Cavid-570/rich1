#!/usr/bin/env python3
"""size_gold.py - XAUUSD / XAGUSD lot hesablayici (trader-budget/size.py-dan uyğunlaşdırılıb).

Yalniz standart kitabxana, şəbəkə yoxdur. Heç nə göndərmir, yalniz hesablayır.

Bir siqnal üçün neçə lot: 3 limitdən ƏN KİÇİYİ qazanır (orijinaldakı kimi):
  risk      hesab * max_risk_pct / (contract_size * SL məsafəsi)
  margin    hesab * max_margin_pct / (contract_size * qiymət / leverage)
  max lot   config-dəki max_lot

Lot lot_step-ə görə AŞAĞI yuvarlaqlanır. 0 lot (SL çox uzaqdır) = sadə imtina, siqnal yoxdur.
Canlı qiymət siqnalın girişindən pis tərəfə qaçıbsa (buy: yuxarı, sell: aşağı), risk canlı
qiymətdən ölçülür, çünki eyni SL ilə zərər böyüyür.

Bot-dan istifadə:
    from size_gold import size_trade, report, SizeError
    s = size_trade(sig, cfg, live_price=tick_price)
    if s["refusal"]: ...  # göndərmə
    else: s["lots"], s["risk_usd"], s["rr"]

sig = {"symbol": "XAUUSD", "side": "buy", "entry": 4000.0, "sl": 3990.0, "tp": 4020.0}
"""

import datetime

DEFAULTS = {
    "account_usd": 1000.0,
    "max_risk_pct": 1.0,
    "min_rr": 2.0,
    # 1 lotda unsiya sayı: MT5-də simvola sağ klik > Specification ilə yoxla.
    "contract_size": {"XAUUSD": 100, "XAGUSD": 5000},
    "lot_step": 0.01, "min_lot": 0.01, "max_lot": 1.0,
    "leverage": 100,            # broker-dən asılıdır (1:100, 1:500 ...)
    "max_margin_pct": 30.0,     # hesabın neçə %-i margin kimi istifadə oluna bilər
    "fresh_minutes": 2,         # canlı qiymət bundan köhnədirsə istifadə olunmur
}
EPS = 1e-9


class SizeError(Exception):
    pass


def _f(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _floor_step(x, step):
    return round(int(x / step + EPS) * step, 2)


def _fresh(live_time, now, minutes):
    """live_time verilməyibsə qiymət təzə sayılır (çağıran MT5 tick-ini indi alıb)."""
    if live_time is None:
        return True
    now = now or datetime.datetime.now(datetime.timezone.utc)
    age = (now - live_time).total_seconds()
    return -60 <= age <= minutes * 60


def size_trade(sig, cfg=None, live_price=None, live_time=None, now=None):
    c = dict(DEFAULTS)
    c.update(cfg or {})
    sym = str(sig.get("symbol", "")).strip().upper()
    side = str(sig.get("side", "")).strip().lower()
    if sym not in c["contract_size"]:
        raise SizeError("%r üçün contract_size yoxdur %s" % (sym, list(c["contract_size"])))
    if side not in ("buy", "sell"):
        raise SizeError("side buy və ya sell olmalıdır, gəldi %r" % sig.get("side"))
    entry, sl, tp = _f(sig.get("entry")), _f(sig.get("sl")), _f(sig.get("tp"))
    if not (entry and sl and tp):
        raise SizeError("entry, sl və tp müsbət ədəd olmalıdır")
    long = side == "buy"

    # istinad qiyməti: siqnalın girişi, yaxud pis tərəfə qaçmış TƏZƏ canlı qiymət
    ref, ref_from = entry, "siqnal"
    note = None
    lp = _f(live_price)
    if lp is not None:
        if not _fresh(live_time, now, c["fresh_minutes"]):
            note = "canlı qiymət %d dəqiqədən köhnədir: istifadə olunmadı" % c["fresh_minutes"]
        elif (long and lp > entry) or (not long and lp < entry):
            ref, ref_from = lp, "canlı qiymət"
            note = "canlı qiymət %.2f siqnalın girişindən (%.2f) pis tərəfdədir: risk %.2f-dən ölçüldü" % (
                lp, entry, lp)

    if (long and sl >= ref) or (not long and sl <= ref):
        raise SizeError("SL %s girişin (%s) %s olmalıdır" % (sl, ref, "altında" if long else "üstündə"))
    if (long and tp <= ref) or (not long and tp >= ref):
        raise SizeError("TP %s girişin (%s) %s olmalıdır: hərəkət artıq olub, siqnalı atla"
                        % (tp, ref, "üstündə" if long else "altında"))

    cs = float(c["contract_size"][sym])
    dist = round(abs(ref - sl), 5)
    rr = round(abs(tp - ref) / dist, 2)
    step, min_lot = float(c["lot_step"]), float(c["min_lot"])
    acct = float(c["account_usd"])

    risk_cap = acct * float(c["max_risk_pct"]) / 100.0
    margin_cap = acct * float(c["max_margin_pct"]) / 100.0
    margin_per_lot = cs * ref / float(c["leverage"])
    limits = [
        {"name": "risk", "lots": _floor_step(risk_cap / (cs * dist), step),
         "how": "$%.2f risk limiti / (%g x %.2f SL məsafəsi)" % (risk_cap, cs, dist)},
        {"name": "margin", "lots": _floor_step(margin_cap / margin_per_lot, step),
         "how": "$%.2f margin limiti / $%.2f bir lotun margini" % (margin_cap, margin_per_lot)},
        {"name": "max lot", "lots": _floor_step(float(c["max_lot"]), step),
         "how": "config max_lot"},
    ]
    lots = min(l["lots"] for l in limits)
    bound = next(l["name"] for l in limits if l["lots"] == lots)
    for l in limits:
        l["binds"] = l["name"] == bound

    refusal = None
    if lots < min_lot - EPS:
        lots = 0.0
        if bound == "risk":
            refusal = ("minimum lot (%.2f) bu SL məsafəsində (%.2f) $%.2f risk edir, limitin $%.2f. "
                       "Siqnal yoxdur: SL-i yaxınlaşdır və ya hesabı artır."
                       % (min_lot, dist, min_lot * cs * dist, risk_cap))
        elif bound == "margin":
            refusal = ("minimum lot (%.2f) üçün $%.2f margin lazımdır, limitin $%.2f. Siqnal yoxdur."
                       % (min_lot, min_lot * margin_per_lot, margin_cap))
        else:
            refusal = "max_lot minimum lotdan kiçikdir: config səhvdir."
    elif rr < float(c["min_rr"]) - EPS:
        refusal = ("RR %.2f (giriş %.2f, SL %.2f, TP %.2f) minimum %.2f-dən aşağıdır. "
                   "Siqnal yoxdur." % (rr, ref, sl, tp, float(c["min_rr"])))

    return {
        "symbol": sym, "side": side, "entry_signal": entry, "entry": ref, "entry_from": ref_from,
        "sl": sl, "tp": tp, "sl_distance": dist, "rr": rr, "limits": limits,
        "lots": lots, "bound_by": bound,
        "risk_usd": round(lots * cs * dist, 2), "margin_usd": round(lots * margin_per_lot, 2),
        "note": note, "refusal": refusal,
    }


def report(s):
    lines = ["%s %s, giriş %.2f (%s), SL %.2f, TP %.2f, SL məsafəsi %.2f, RR %.2f"
             % (s["symbol"], s["side"], s["entry"], s["entry_from"], s["sl"], s["tp"], s["sl_distance"], s["rr"])]
    if s["note"]:
        lines.append(s["note"])
    lines.append("")
    lines.append("Limitlər (ən kiçiyi qazanır):")
    for l in s["limits"]:
        lines.append("  %-8s %-55s %5.2f lot%s" % (l["name"], l["how"], l["lots"], "  <- qazanır" if l["binds"] else ""))
    lines.append("")
    if s["refusal"]:
        lines.append("Siqnal yoxdur: " + s["refusal"])
    else:
        lines.append("Ölçü: %.2f lot. SL-də maksimum zərər $%.2f, margin $%.2f."
                     % (s["lots"], s["risk_usd"], s["margin_usd"]))
        lines.append("SL zəmanət deyil: sürətli bazarda və ya gap-də SL-dən pis qiymətdə dola bilər.")
    return "\n".join(lines)


if __name__ == "__main__":
    demo = {"symbol": "XAUUSD", "side": "buy", "entry": 4000.0, "sl": 3990.0, "tp": 4020.0}
    print(report(size_trade(demo)))
