#!/usr/bin/env python3
"""timemachine_gold.py - siqnalı göndərməzdən əvvəl simulyasiya (trader-timemachine/timemachine.py-dan uyğunlaşdırılıb).

Yalniz standart kitabxana, ŞƏBƏKƏ YOXDUR (tarixi şamları MT5-dən sən ötürürsən). Heç nə göndərmir.
Asılılıq: entry_gold.py və exit_gold.py eyni qovluqda olmalıdır.

İki hissə (orijinaldakı kimi):
  1. Monte Carlo: giriş qiymətindən növbəti `horizon` şamı 10 000 dəfə təsadüfi "oynayır".
     Hər addımda tarixi şamlardan BİR ŞAM bütöv seçilir (əvvəlki close-a nisbətlər: high, low, close),
     eyni UTC saat slotundan (± window slot), cari qiymətə miqyaslanır. London/NY və Asia saatlarının
     fərqli volatilliyi beləcə saxlanır. Hər şamda SL TP-dən ƏVVƏL yoxlanır (konservativ).
     Nəticə: target əvvəl / stop əvvəl / heç biri, orta R, "yaşıl" faizi.
  2. History: eyni setup qaydası (entry_gold detektoru + exit_gold SL/TP) bütün keçmiş şamlarda
     yenidən işlədilir, sessiya pəncərəsi və tək-tək (üst-üstə düşməyən) trade qaydası ilə.

Orijinaldan fərq: sessiya yoxdur (qızıl ~24/5), slot = günün UTC vaxtı; spread modeli var
(MT5 şamları BID-dir: buy ask-dan girir, sell bid-dən, SL/TP-nin dəyməsi buna görə sürüşür).
Ardıcıl olmayan şamlar (həftə sonu, gündəlik fasilə) ratio hovuzuna salınmır.

Verdikt: yalniz bir tərəfə (target və ya stop) çatan replay-lərdə target payı, başabaş payı 1/(1+R) ilə
müqayisə olunur (1R-də 50 %, 2R-də 33 %). Fərq <5 bal: başabaş, 5-15: meyl, >=15: güclü.

Bu proqnoz deyil: keçmiş şamlardan qurulmuş simulyasiyadır. Xəbər, gap və spread genişlənməsi
keçmişdə olmayan şeylər edə bilər.
"""

import datetime
import json
import random
import statistics

from entry_gold import _structure_events
from exit_gold import PlanError, plan_exit

DEFAULTS = {
    "replays": 10000, "seed": 19, "window": 2,
    "horizon": 24,            # şam sayı (M5-də 24 = 2 saat)
    "spread": 0.0,            # qiymət vahidi ilə (məs. XAUUSD 0.30)
    "min_days": 20, "min_pairs": 2000,
    "swing_n": 2, "include_range": False,
    # History üçün: risk_gold ilə EYNİ olsun ki, backtest real botu əks etdirsin
    "sessions_utc": [("07:00", "11:00"), ("12:30", "16:30")],
    "trade_days": [0, 1, 2, 3, 4],
    "exit_cfg": None,         # exit_gold DEFAULTS üzərinə yazmaq üçün
}
COIN_FLIP, STRONG, MANY_NEITHER = 0.05, 0.15, 0.40


class TMError(Exception):
    pass


def _hm(text):
    h, m = str(text).split(":")
    return datetime.time(int(h), int(m))


def _spd(step):
    if step <= 0 or 86400 % step:
        raise TMError("step 86400-ü bölməlidir (60, 300, 900, 1800, 3600 saniyə)")
    return 86400 // step


def clean_bars(bars):
    """Vaxta görə sıralı, təkrarsız şamlar."""
    seen = {}
    for b in bars:
        seen[int(b["t"])] = b
    return [dict(seen[t], t=t) for t in sorted(seen)]


# ---------------------------------------------------------------- Monte Carlo

def build_pool(bars, step):
    """pool[slot] = həmin UTC slotundakı şamların (high, low, close) / əvvəlki close nisbətləri.
    Yalniz ardıcıl şamlar cütləşir (həftə sonu və fasilə hovuzu korlamır)."""
    pool = [[] for _ in range(_spd(step))]
    allp, days = [], set()
    for prev, b in zip(bars, bars[1:]):
        if b["t"] - prev["t"] != step or prev["c"] <= 0:
            continue
        pc = prev["c"]
        r = (b["h"] / pc, b["l"] / pc, b["c"] / pc)
        pool[(b["t"] % 86400) // step].append(r)
        allp.append(r)
        days.add(b["t"] // 86400)
    return pool, allp, len(days)


def _levels(side, entry, stop, target, spread):
    """(başlanğıc bid, SL səviyyəsi, TP səviyyəsi) bid qiymətində."""
    if side == "buy":
        return entry - spread, stop, target
    return entry, stop - spread, target - spread


def _r_close(side, entry, risk, p, spread):
    return (p - entry) / risk if side == "buy" else (entry - (p + spread)) / risk


def simulate(pool, allp, step, entry_ts, side, entry, stop, target, spread, horizon, replays, seed, window):
    spd = len(pool)
    risk = abs(entry - stop)
    r_target = round(abs(target - entry) / risk, 4)
    start, stop_l, tgt_l = _levels(side, entry, stop, target, spread)
    long = side == "buy"
    s0 = ((entry_ts + step) % 86400) // step          # giriş şamından sonrakı ilk şamın slotu
    rng = random.Random(seed)
    choice, randint = rng.choice, rng.randint
    cnt = {"target": 0, "stop": 0, "close": 0}
    green, Rs = 0, []
    for _ in range(replays):
        p, outcome = start, "close"
        for i in range(horizon):
            j = (s0 + i + (randint(-window, window) if window else 0)) % spd
            h, l, c = choice(pool[j] or allp)
            hi, lo = p * h, p * l
            if long:
                if lo <= stop_l:
                    outcome = "stop"
                    break
                if hi >= tgt_l:
                    outcome = "target"
                    break
            else:
                if hi >= stop_l:
                    outcome = "stop"
                    break
                if lo <= tgt_l:
                    outcome = "target"
                    break
            p = p * c
        cnt[outcome] += 1
        R = r_target if outcome == "target" else -1.0 if outcome == "stop" else _r_close(side, entry, risk, p, spread)
        Rs.append(R)
        if R > 0:
            green += 1
    return {"replays": replays, "seed": seed, "window": window, "horizon": horizon,
            "p_target": round(cnt["target"] / replays, 4), "p_stop": round(cnt["stop"] / replays, 4),
            "p_neither": round(cnt["close"] / replays, 4), "p_green": round(green / replays, 4),
            "avg_R": round(statistics.mean(Rs), 3), "r_at_target": r_target}


# ---------------------------------------------------------------- history (eyni qayda keçmişdə)

def history_replay(bars, step, rule, side, cfg):
    """rule = {"symbol", "setup": bos|sweep, "target_r", "stop": None|"atr:1.5"|"dist:10"}.
    stop=None: strukturdan (swing/sweep). Üst-üstə düşməyən trade-lər, sessiya filtri ilə."""
    if rule["setup"] not in ("bos", "sweep"):
        return {"skipped": "history yalniz bos və sweep üçündür, bu plan %r" % rule["setup"], "triggered": 0}
    events = _structure_events(bars, rule["setup"], side, int(cfg["swing_n"]), bool(cfg["include_range"]))
    sess, tdays = cfg["sessions_utc"], cfg["trade_days"]
    trades, busy, skipped = [], -1, 0
    for ev in events:
        i = ev["i"]
        if i <= busy or i + 1 >= len(bars):
            continue
        u = datetime.datetime.fromtimestamp(bars[i]["t"] + step, tz=datetime.timezone.utc)
        if u.weekday() not in tdays:
            continue
        tm = u.time().replace(second=0, microsecond=0)
        if sess and not any(_hm(a) <= tm < _hm(b) for a, b in sess):
            continue
        entry = bars[i]["c"]
        stop_text = rule.get("stop") or "%s:%s" % (ev["sl_kind"], ev["sl_level"])
        try:
            plan, _ = plan_exit(rule["symbol"], side, entry, stop_text, "%gR" % rule["target_r"],
                                bars[max(0, i - 30):i + 1], cfg.get("exit_cfg"), cfg["spread"] or None)
        except PlanError:
            skipped += 1
            continue
        risk = plan["risk_distance"]
        _, stop_l, tgt_l = _levels(side, plan["entry"], plan["sl"], plan["tp"], cfg["spread"])
        outcome, end, cl = "close", i, bars[i]["c"]
        for k in range(1, int(cfg["horizon"]) + 1):
            if i + k >= len(bars) or bars[i + k]["t"] - bars[i]["t"] != k * step:
                break                                   # boşluq (həftə sonu): burada bağla
            b = bars[i + k]
            end, cl = i + k, b["c"]
            if side == "buy":
                hit_stop, hit_tp = b["l"] <= stop_l, b["h"] >= tgt_l
            else:
                hit_stop, hit_tp = b["h"] >= stop_l, b["l"] <= tgt_l
            if hit_stop:
                outcome = "stop"
                break
            if hit_tp:
                outcome = "target"
                break
        R = plan["rr"] if outcome == "target" else -1.0 if outcome == "stop" else \
            _r_close(side, plan["entry"], risk, cl, cfg["spread"])
        busy = end
        trades.append({"time": u.strftime("%Y-%m-%d %H:%M UTC"), "entry": plan["entry"], "sl": plan["sl"],
                       "tp": plan["tp"], "outcome": outcome, "R": round(R, 2)})
    n = len(trades)
    return {"triggered": n, "skipped_plans": skipped,
            "target": sum(1 for t in trades if t["outcome"] == "target"),
            "stop": sum(1 for t in trades if t["outcome"] == "stop"),
            "close": sum(1 for t in trades if t["outcome"] == "close"),
            "green": sum(1 for t in trades if t["R"] > 0),
            "avg_R": round(statistics.mean(t["R"] for t in trades), 3) if n else None,
            "rule": rule, "trades": trades[-20:]}


# ---------------------------------------------------------------- verdikt

def lean(mc):
    pt, ps = mc["p_target"], mc["p_stop"]
    if pt + ps <= 0:
        return None
    share, even = pt / (pt + ps), 1.0 / (1.0 + mc["r_at_target"])
    return share - even, share, even


def verdict(mc):
    lv = lean(mc)
    if lv is None:
        return "Heç bir replay horizon içində nə target, nə stop-a çatmadı: nəticəni son qiymət həll edir."
    d, share, even = lv
    r = mc["r_at_target"]
    if abs(d) < COIN_FLIP:
        head = "Yazı-tura yaxınlığında" if abs(r - 1) < 0.005 else "Başabaş yaxınlığında"
    elif abs(d) < STRONG:
        head = "Hədəfə tərəf meyl" if d > 0 else "Stopa tərəf meyl"
    else:
        head = "Güclü şəkildə hədəfə tərəf" if d > 0 else "Güclü şəkildə stopa tərəf"
    odds = "target əvvəl %.1f %%, stop əvvəl %.1f %%" % (100 * mc["p_target"], 100 * mc["p_stop"])
    if abs(r - 1) < 0.005:
        return "%s: %s." % (head, odds)
    return "%s: %gR-də target bir tərəfə çatanların %.0f %%-ində əvvəl gəlməlidir; gəldi %.0f %% (%s)." % (
        head, round(r, 2), 100 * even, 100 * share, odds)


def verdict_notes(mc):
    notes, lv = [], lean(mc)
    if mc["p_neither"] > MANY_NEITHER and lv is not None:
        notes.append("Replay-lərin %.1f %%-i horizon içində heç birinə çatmadı; onları son qiymət həll edir. "
                     "Horizon qısa olanda uzaq target əziyyət çəkir, verdikti ehtiyatla oxu (horizon-u artırmağı sına)."
                     % (100 * mc["p_neither"]))
    if lv and abs(lv[0]) >= COIN_FLIP and mc["avg_R"] != 0 and (mc["avg_R"] > 0) != (lv[0] > 0):
        notes.append("Orta R %+.3f: heç birinə çatmayanlar bunu əks istiqamətə çəkir." % mc["avg_R"])
    return notes


# ---------------------------------------------------------------- əsas funksiya

def time_machine(bars, plan, step, cfg=None):
    """bars: [{t,o,h,l,c,v}] UTC (entry_gold.from_mt5 ilə). plan: exit_gold planı +
    {"entry_ts": giriş şamının AÇILIŞ unix vaxtı, "setup": "bos"|"sweep"|"level", "stop_override": None|"atr:1.5"}."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    side = plan["side"]
    if side not in ("buy", "sell"):
        raise TMError("side buy və ya sell olmalıdır")
    entry, sl, tp = float(plan["entry"]), float(plan["sl"]), float(plan["tp"])
    long = side == "buy"
    if (long and not sl < entry < tp) or (not long and not tp < entry < sl):
        raise TMError("plan düzgün deyil: %s üçün %s" % (side, "sl < entry < tp" if long else "tp < entry < sl"))
    if not 1 <= int(c["replays"]) <= 1000000:
        raise TMError("replays 1 ilə 1 000 000 arasında olmalıdır")
    if not 0 <= int(c["window"]) <= 10:
        raise TMError("window 0 ilə 10 arasında olmalıdır")
    bars = clean_bars(bars)
    pool, allp, days = build_pool(bars, step)
    if days < c["min_days"] or len(allp) < c["min_pairs"]:
        raise TMError("tarixi data azdır: %d gün, %d şam cütü (lazım: %d gün, %d cüt)"
                      % (days, len(allp), c["min_days"], c["min_pairs"]))
    mc = simulate(pool, allp, step, int(plan["entry_ts"]), side, entry, sl, tp, float(c["spread"]),
                  int(c["horizon"]), int(c["replays"]), int(c["seed"]), int(c["window"]))
    rule = {"symbol": plan["symbol"], "setup": plan.get("setup", "bos"), "target_r": plan["rr"],
            "stop": plan.get("stop_override")}
    hist = history_replay(bars, step, rule, side, c)
    return {"plan": {k: plan[k] for k in ("symbol", "side", "entry", "sl", "tp", "rr") if k in plan},
            "step": step, "days": days, "pairs": len(allp), "spread": c["spread"], "mc": mc, "history": hist,
            "verdict": verdict(mc), "verdict_notes": verdict_notes(mc),
            "note": "Keçmiş şamlardan qurulmuş simulyasiyadır, proqnoz deyil: xəbər, gap və spread genişlənməsi "
                    "keçmişdə olmayan şeylər edə bilər. Eyni seed, eyni nəticə."}


def report(doc):
    p, m, h = doc["plan"], doc["mc"], doc["history"]
    mins = m["horizon"] * doc["step"] // 60
    out = ["%s %s: giriş %.2f, SL %.2f, TP %.2f (%.2fR)" % (p["symbol"], p["side"], p["entry"], p["sl"], p["tp"],
                                                            p["rr"]),
           "%s replay, növbəti %d şam (%d dəq), seed %d, spread %.2f" % (
               "{:,}".format(m["replays"]), m["horizon"], mins, m["seed"], doc["spread"]),
           "Şamlar son %d günün %d şam cütündən, eyni UTC saat slotundan (±%d slot)." % (
               doc["days"], doc["pairs"], m["window"]), "",
           "  target əvvəl   %.1f %%" % (100 * m["p_target"]),
           "  stop əvvəl     %.1f %%" % (100 * m["p_stop"]),
           "  heç biri       %.1f %%  horizon sonunda hələ açıq" % (100 * m["p_neither"]),
           "  yaşıl          %.1f %%  target əvvəl, ya da sonda qazancda" % (100 * m["p_green"]),
           "  orta R         %+.3f (%.2fR target, -1R stop)" % (m["avg_R"], m["r_at_target"]), ""]
    if h.get("skipped"):
        out.append("History: " + h["skipped"])
    elif h["triggered"]:
        out.append("History: eyni qayda keçmişdə %d dəfə işlədi: %d target, %d stop, %d heç biri. Orta R %+.3f."
                   % (h["triggered"], h["target"], h["stop"], h["close"], h["avg_R"]))
        if h["skipped_plans"]:
            out.append("  (%d siqnal exit_gold tərəfindən imtina edildi: SL çox yaxın və s.)" % h["skipped_plans"])
    else:
        out.append("History: eyni qayda bu data içində heç işləmədi%s." % (
            " (%d siqnal exit_gold tərəfindən imtina edildi: SL çox yaxın və s.)" % h["skipped_plans"]
            if h.get("skipped_plans") else ""))
    out += ["", doc["verdict"]] + doc["verdict_notes"] + ["", doc["note"] + " Repeat: seed %d." % m["seed"]]
    return out


if __name__ == "__main__":
    # Demo: SİNTETİK şamlar (təsadüfi yürüyüş), real qızıl datası deyil. Yalniz formatı göstərir.
    rng = random.Random(1)
    step, t, p, bars = 300, 1700000000 - 1700000000 % 86400, 4000.0, []
    for d in range(70):
        day0 = t + d * 86400
        if datetime.datetime.fromtimestamp(day0, tz=datetime.timezone.utc).weekday() >= 5:
            continue
        for k in range(288):
            ts = day0 + k * step
            hr = (k * step) // 3600
            vol = 0.9 if 7 <= hr < 17 else 0.35
            o = p
            c = o + rng.gauss(0, vol)
            bars.append({"t": ts, "o": o, "h": max(o, c) + abs(rng.gauss(0, vol / 3)),
                         "l": min(o, c) - abs(rng.gauss(0, vol / 3)), "c": c, "v": 100})
            p = c
    # giriş: son günün 08:30 UTC şamı (London sessiyası)
    last = [b for b in bars if b["t"] % 86400 == 8 * 3600 + 1800][-1]
    entry = round(last["c"], 2)
    plan = {"symbol": "XAUUSD", "side": "buy", "entry": entry, "sl": round(entry - 6, 2),
            "tp": round(entry + 12, 2), "rr": 2.0, "entry_ts": last["t"], "setup": "bos"}
    print("\n".join(report(time_machine(bars, plan, step, {"spread": 0.3}))))
