#!/usr/bin/env python3
"""risk_gold.py - XAUUSD / XAGUSD siqnal risk yoxlayicisi.

trader-risk/check.py faylindan uyğunlaşdırılıb. Yalniz standart kitabxana, şəbəkə yoxdur.
Siqnal Telegram-a getməzdən ƏVVƏL yoxlanır: PASS (göndər) və ya BLOCK (göndərmə + səbəb).

Bot-dan istifadə:
    from risk_gold import check_signal, load_history, record
    hist = load_history("state/signals.json")
    res = check_signal(sig, cfg, hist)
    if res["verdict"] == "PASS":
        # Telegram-a göndər, res["lots"] ilə birlikdə
        record("state/signals.json", sig, res)

sig = {"symbol": "XAUUSD", "side": "buy", "entry": 4000.0, "sl": 3990.0,
       "tp": 4020.0, "score": 85, "spread": 0.30}

Bütün vaxtlar UTC-dir (Bakı = UTC+4: 07:00 UTC = 11:00 Bakı).
"""

import datetime
import json
import os
import sys

DEFAULTS = {
    "account_usd": 1000.0,
    "max_risk_pct": 1.0,            # bir siqnalda hesabın neçə %-i riskdə
    "max_daily_risk_pct": 3.0,      # bu günkü siqnalların cəmi risk limiti
    "max_signals_per_day": 3,
    "cooldown_minutes": 60,         # iki siqnal arasında minimum fasilə (anti-overtrading)
    "min_score": 80,
    "min_rr": 2.0,
    "symbols": ["XAUUSD", "XAGUSD"],
    # 1 lotda unsiya sayı. MT5-də simvol spesifikasiyasından yoxla (broker-dən asılıdır).
    "contract_size": {"XAUUSD": 100, "XAGUSD": 5000},
    # Qiymət vahidi ilə (dollar). Nümunə dəyərlərdir, öz strategiyana görə dəyiş.
    "max_spread": {"XAUUSD": 0.40, "XAGUSD": 0.05},
    "stop_range": {"XAUUSD": (3.0, 25.0), "XAGUSD": (0.15, 1.0)},   # min, max SL məsafəsi
    "lot_step": 0.01, "min_lot": 0.01, "max_lot": 1.0,
    "trade_days": [0, 1, 2, 3, 4],              # 0=Bazar ertəsi ... 4=Cümə
    "friday_cutoff_utc": "20:00",               # cümə axşamı bu saatdan sonra yeni siqnal yox
    "sessions_utc": [("07:00", "11:00"), ("12:30", "16:30")],   # London / New York killzone nümunəsi
    "blackouts_utc": [],                        # xəbər pəncərələri: [("2026-11-26 13:30", "2026-11-26 15:00")]
}


def _cfg(user):
    c = dict(DEFAULTS)
    c.update(user or {})
    return c


def _hm(text):
    h, m = str(text).split(":")
    return datetime.time(int(h), int(m))


def _utc(text):
    dt = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _num(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def lot_size(c, symbol, entry, sl):
    """Riskə görə lot: lot = risk_usd / (contract_size * SL məsafəsi), addıma görə aşağı yuvarlaqlanır."""
    dist = abs(entry - sl)
    risk_usd = c["account_usd"] * c["max_risk_pct"] / 100.0
    raw = risk_usd / (c["contract_size"][symbol] * dist)
    steps = int(raw / c["lot_step"] + 1e-9)
    return round(min(steps * c["lot_step"], c["max_lot"]), 2)


def check_signal(sig, cfg=None, history=None, now=None):
    c = _cfg(cfg)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    history = history or []
    reasons, warns, info = [], [], []

    sym = str(sig.get("symbol", "")).upper()
    side = str(sig.get("side", "")).lower()
    entry, sl, tp = _num(sig.get("entry")), _num(sig.get("sl")), _num(sig.get("tp"))
    lots = risk_usd = rr = None

    # format
    if sym not in c["symbols"]:
        reasons.append("format: %r icazəli simvol deyil %s" % (sym, c["symbols"]))
    if side not in ("buy", "sell"):
        reasons.append("format: side buy və ya sell olmalıdır, gəldi %r" % sig.get("side"))
    if not (entry and sl and tp):
        reasons.append("format: entry, sl və tp müsbət ədəd olmalıdır")

    # bal
    score = sig.get("score")
    if not isinstance(score, (int, float)) or score < c["min_score"]:
        reasons.append("score: %s, minimum %s" % (score, c["min_score"]))

    if sym in c["symbols"] and side in ("buy", "sell") and entry and sl and tp:
        long = side == "buy"
        # SL / TP düzgün tərəfdədir?
        if (long and not sl < entry < tp) or (not long and not tp < entry < sl):
            reasons.append("stop: %s üçün %s düzülüşü səhvdir (entry %s, sl %s, tp %s)"
                           % (side, "sl < entry < tp" if long else "tp < entry < sl", entry, sl, tp))
        else:
            dist = abs(entry - sl)
            lo, hi = c["stop_range"][sym]
            if dist < lo or dist > hi:
                reasons.append("stop: SL məsafəsi %.2f, icazəli aralıq %s-%s" % (dist, lo, hi))
            rr = round(abs(tp - entry) / dist, 2)
            if rr < c["min_rr"] - 1e-9:
                reasons.append("reward:risk: %.2f, minimum %s" % (rr, c["min_rr"]))
            # lot və risk
            lots = lot_size(c, sym, entry, sl)
            if lots < c["min_lot"] - 1e-9:
                reasons.append("lot: bu SL məsafəsində %s%% riskə minimum lot (%s) belə sığmır"
                               % (c["max_risk_pct"], c["min_lot"]))
            else:
                risk_usd = round(lots * c["contract_size"][sym] * dist, 2)
                info.append("lot %.2f, SL məsafəsi %.2f, risk $%.2f, RR %.2f" % (lots, dist, risk_usd, rr))

    # spread
    spread = sig.get("spread")
    if spread is None:
        warns.append("spread verilməyib, yoxlanmadı")
    elif sym in c["max_spread"] and spread > c["max_spread"][sym]:
        reasons.append("spread: %s, maksimum %s" % (spread, c["max_spread"][sym]))

    # vaxt: gün, cümə kəsimi, sessiya, xəbər
    t = now.time().replace(second=0, microsecond=0)
    if now.weekday() not in c["trade_days"]:
        reasons.append("window: bu gün ticarət günü deyil (həftə günü %d)" % now.weekday())
    elif now.weekday() == 4 and t >= _hm(c["friday_cutoff_utc"]):
        reasons.append("window: cümə günü %s UTC-dən sonra yeni siqnal yoxdur" % c["friday_cutoff_utc"])
    if c["sessions_utc"] and not any(_hm(a) <= t < _hm(b) for a, b in c["sessions_utc"]):
        reasons.append("window: %s UTC sessiyadan kənardır %s" % (t.strftime("%H:%M"), c["sessions_utc"]))
    for a, b in c["blackouts_utc"]:
        if _utc(a) <= now <= _utc(b):
            reasons.append("news: xəbər pəncərəsi %s - %s UTC" % (a, b))

    # tarixçə: cooldown, gündəlik say, gündəlik risk
    today = now.date()
    today_h = [h for h in history if _utc(h["time"]).date() == today]
    for h in history:
        age = (now - _utc(h["time"])).total_seconds() / 60.0
        if 0 <= age < c["cooldown_minutes"]:
            reasons.append("cooldown: son siqnaldan %.0f dəq keçib, minimum %d" % (age, c["cooldown_minutes"]))
            break
    if len(today_h) >= c["max_signals_per_day"]:
        reasons.append("daily limit: bu gün artıq %d siqnal var (limit %d)"
                       % (len(today_h), c["max_signals_per_day"]))
    if risk_usd is not None:
        used = sum(float(h.get("risk_usd") or 0) for h in today_h)
        cap = c["account_usd"] * c["max_daily_risk_pct"] / 100.0
        info.append("bu gün əvvəl: $%.2f / $%.2f gündəlik risk" % (used, cap))
        if used + risk_usd > cap + 0.005:
            reasons.append("daily risk: $%.2f + $%.2f = $%.2f, limit $%.2f"
                           % (used, risk_usd, used + risk_usd, cap))

    return {"verdict": "BLOCK" if reasons else "PASS", "symbol": sym, "side": side,
            "lots": lots, "risk_usd": risk_usd, "rr": rr,
            "reasons": reasons, "warnings": warns, "info": info}


def load_history(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def record(path, sig, res, now=None):
    """Yalniz PASS olan siqnalı tarixçəyə yazır (cooldown və gündəlik limit üçün)."""
    if res["verdict"] != "PASS":
        return
    now = now or datetime.datetime.now(datetime.timezone.utc)
    hist = load_history(path)
    hist.append({"time": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "symbol": res["symbol"],
                 "side": res["side"], "risk_usd": res["risk_usd"]})
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(hist, fh, indent=2)
    os.replace(tmp, path)


def _print(res):
    print(res["verdict"], res["side"], res["symbol"], "lot", res["lots"])
    for x in res["info"]:
        print("   ", x)
    for x in res["reasons"]:
        print("  -", x)
    for x in res["warnings"]:
        print("  ~", x)


if __name__ == "__main__":
    # Demo: Bazar ertəsi 08:30 UTC (Bakı 12:30). Qiymətlər nümunədir.
    demo_now = datetime.datetime(2026, 11, 23, 8, 30, tzinfo=datetime.timezone.utc)
    demo = {"symbol": "XAUUSD", "side": "buy", "entry": 4000.0, "sl": 3990.0,
            "tp": 4020.0, "score": 85, "spread": 0.30}
    _print(check_signal(demo, None, [], demo_now))
    sys.exit(0)
