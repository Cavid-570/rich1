#!/usr/bin/env python3
"""entry_gold.py - XAUUSD / XAGUSD giriş siqnalı detektoru (trader-entry/entry.py-dan uyğunlaşdırılıb).

Yalniz standart kitabxana, ŞƏBƏKƏ YOXDUR (şamları MT5-dən sən ötürürsən). Heç nə göndərmir.
Orijinaldakı əsas qayda saxlanıb: şam YALNIZ BAĞLANANDAN sonra sayılır və wick trigger deyil,
BAĞLANIŞ (close) trigger-dir. Formalaşan şam atılır. Həm buy, həm sell.

Setup-lar:
  level  ilk bağlanış səviyyədən kənarda (buy: close > level, sell: close < level). level=... lazımdır.
  bos    struktur qırılması. Son təsdiqlənmiş swing high/low bağlanışla qırılır:
           trend yuxarı + swing high qırılır   -> buy  BOS   (davam)
           trend aşağı + swing high qırılır    -> buy  CHoCH (dönüş)
           trend aşağı + swing low qırılır     -> sell BOS
           trend yuxarı + swing low qırılır    -> sell CHoCH
         Trend: son 2 swing high və son 2 swing low eyni istiqamətdədirsə. Range-də qırılma sayılmır
         (include_range=True ilə BREAK kimi sayılır).
  sweep  likvidlik sweep: wick son swing low-un altına keçir, amma close geri yuxarıda bağlanır
         (buy); sell üçün əksi. Sweep-in ucu SL üçün saxlanır.

Hindsight yoxdur: swing yalniz swing_n şam sağdan təsdiqləndikdən sonra istifadə olunur.

Status: triggered (trigger ən çox max_age_bars şam əvvəl olub), stale (trigger olub, amma köhnədir:
gec giriş başqa trade-dir), waiting (hələ yoxdur), no-data (şam azdır).

exit_gold ilə birləşmə:
    res = evaluate(bars, now, "bos", "buy", step=300)
    if res["status"] == "triggered":
        plan, w = plan_exit("XAUUSD", res["side"], res["trigger"]["price"],
                            stop_rule(res) or "atr:1.5", "2R", bars)

MT5 XƏBƏRDARLIĞI: MT5-in bar vaxtı BROKER server vaxtıdır, UTC deyil (adətən UTC+2/+3).
from_mt5(rates, server_offset_hours=...) ilə UTC-yə çevir. Yoxla: son şamın vaxtı real vaxtla uyğundurmu.
"""

import datetime

DEFAULTS = {
    "swing_n": 2,            # swing üçün hər tərəfdə neçə şam
    "lookback": 80,          # son neçə bağlanmış şama baxılır
    "max_age_bars": 1,       # trigger ən çox bu qədər şam əvvəl olmalıdır (1 = ən son şam)
    "min_volume_x": None,    # trigger şamının tick-həcmi son vol_bars şamın ortalamasının neçə qatı
    "vol_bars": 20,
    "include_range": False,  # range-də qırılmanı BREAK kimi say
    "min_bars": 12,
}
BAKU = datetime.timedelta(hours=4)     # Bakı = UTC+4
SETUPS = ("level", "bos", "sweep")


class EntryError(Exception):
    pass


# ---------------------------------------------------------------- şamlar və vaxt

def from_mt5(rates, server_offset_hours=0):
    """MT5 copy_rates_* nəticəsini {t,o,h,l,c,v} siyahısına çevirir; t = UTC unix saniyə."""
    off = int(server_offset_hours * 3600)
    return [{"t": int(r["time"]) - off, "o": float(r["open"]), "h": float(r["high"]),
             "l": float(r["low"]), "c": float(r["close"]), "v": int(r["tick_volume"])} for r in rates]


def _ts(now):
    return int(now.timestamp())


def closed_bars(bars, now, step):
    """Yalniz bağlanmış şamlar (t + step <= now), vaxta görə sıralı, təkrarsız. Formalaşan şam atılır."""
    seen = {}
    for b in bars:
        seen[int(b["t"])] = b
    now_ts = _ts(now)
    return [seen[t] for t in sorted(seen) if t + step <= now_ts]


def _utc(ts):
    return datetime.datetime.fromtimestamp(int(ts), tz=datetime.timezone.utc)


def _fmt(ts):
    u = _utc(ts)
    b = u + BAKU
    return "%s UTC (Bakı %s)" % (u.strftime("%H:%M"), b.strftime("%H:%M"))


def seconds_until_next_close(now, step, grace=2):
    """Növbəti şamın bağlanmasına qədər saniyə (+ grace). Şam sərhədləri epoch-a görə düzülüb."""
    ts = _ts(now)
    return (ts // step + 1) * step + grace - ts


# ---------------------------------------------------------------- struktur

def swings(bars, n):
    """Swing high/low-lar. Hər biri: i (indeks), p (qiymət), confirm (i + n: nə vaxtdan məlumdur)."""
    H, L = [], []
    for j in range(n, len(bars) - n):
        h, l = bars[j]["h"], bars[j]["l"]
        left, right = bars[j - n:j], bars[j + 1:j + 1 + n]
        if all(h > b["h"] for b in left) and all(h >= b["h"] for b in right):
            H.append({"i": j, "p": h, "confirm": j + n})
        if all(l < b["l"] for b in left) and all(l <= b["l"] for b in right):
            L.append({"i": j, "p": l, "confirm": j + n})
    return H, L


def _trend(hs, ls):
    if len(hs) >= 2 and len(ls) >= 2:
        if hs[-1]["p"] > hs[-2]["p"] and ls[-1]["p"] > ls[-2]["p"]:
            return "up"
        if hs[-1]["p"] < hs[-2]["p"] and ls[-1]["p"] < ls[-2]["p"]:
            return "down"
    return "range"


def _structure_events(bars, setup, side, n, include_range):
    H, L = swings(bars, n)
    out = []
    hs, ls, hp, lp = [], [], 0, 0          # göstəricilərlə O(n): yalniz i anında təsdiqlənmiş swing-lər
    for i, b in enumerate(bars):
        while hp < len(H) and H[hp]["confirm"] <= i:
            hs.append(H[hp])
            hp += 1
        while lp < len(L) and L[lp]["confirm"] <= i:
            ls.append(L[lp])
            lp += 1
        sh = hs[-1] if hs else None
        sl = ls[-1] if ls else None
        trend = _trend(hs, ls)
        if setup == "bos":
            if side == "buy" and sh and sl:
                ok = i > sh["i"] and b["c"] > sh["p"] and all(x["c"] <= sh["p"] for x in bars[sh["i"] + 1:i])
                kind = {"up": "BOS", "down": "CHoCH"}.get(trend, "BREAK" if include_range else None)
                if ok and kind:
                    out.append({"i": i, "type": kind, "level": sh["p"], "sl_level": sl["p"],
                                "sl_kind": "swing", "trend": trend})
            elif side == "sell" and sh and sl:
                ok = i > sl["i"] and b["c"] < sl["p"] and all(x["c"] >= sl["p"] for x in bars[sl["i"] + 1:i])
                kind = {"down": "BOS", "up": "CHoCH"}.get(trend, "BREAK" if include_range else None)
                if ok and kind:
                    out.append({"i": i, "type": kind, "level": sl["p"], "sl_level": sh["p"],
                                "sl_kind": "swing", "trend": trend})
        else:  # sweep: yalniz əks-tərəf swing lazımdır
            if side == "buy" and sl:
                if i > sl["i"] and b["l"] < sl["p"] < b["c"] and all(x["c"] >= sl["p"] for x in bars[sl["i"] + 1:i]):
                    out.append({"i": i, "type": "SWEEP", "level": sl["p"], "sl_level": b["l"],
                                "sl_kind": "sweep", "trend": trend})
            elif side == "sell" and sh:
                if i > sh["i"] and b["h"] > sh["p"] > b["c"] and all(x["c"] <= sh["p"] for x in bars[sh["i"] + 1:i]):
                    out.append({"i": i, "type": "SWEEP", "level": sh["p"], "sl_level": b["h"],
                                "sl_kind": "sweep", "trend": trend})
    return out


def _level_events(bars, side, level, since):
    """Orijinaldakı 'level' setup: səviyyədən kənarda İLK bağlanış."""
    out = []
    for i, b in enumerate(bars):
        if since is not None and b["t"] < since:
            continue
        beyond = b["c"] > level if side == "buy" else b["c"] < level
        if beyond:
            out.append({"i": i, "type": "LEVEL", "level": level, "sl_level": None, "sl_kind": None, "trend": None})
            break
    return out


def _vol_x(bars, i, k):
    prev = bars[max(0, i - k):i]
    if not prev:
        return None
    avg = sum(b["v"] for b in prev) / float(len(prev))
    return (bars[i]["v"] / avg) if avg else None


# ---------------------------------------------------------------- qayda

def evaluate(bars, now, setup, side, step, level=None, since=None, cfg=None):
    """Təmiz funksiya: setup-ın statusu now anında. now = timezone-aware datetime."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    if setup not in SETUPS:
        raise EntryError("setup %s olmalıdır" % " / ".join(SETUPS))
    if side not in ("buy", "sell"):
        raise EntryError("side buy və ya sell olmalıdır")
    if step <= 0:
        raise EntryError("step (şam saniyəsi) 0-dan böyük olmalıdır")
    if setup == "level" and (level is None or float(level) <= 0):
        raise EntryError("level setup üçün level=QİYMƏT lazımdır")

    cb = closed_bars(bars, now, step)[-int(c["lookback"]):]
    res = {"setup": setup, "side": side, "step": step, "status": "waiting", "reason": "",
           "trigger": None, "last": None, "trend": None, "bars_closed": len(cb)}
    if len(cb) < c["min_bars"]:
        res.update(status="no-data", reason="bağlanmış şam azdır: %d, lazım %d" % (len(cb), c["min_bars"]))
        return res
    last = cb[-1]
    res["last"] = {"time": _fmt(last["t"] + step), "close": last["c"]}

    if setup == "level":
        events = _level_events(cb, side, float(level), since)
    else:
        events = _structure_events(cb, setup, side, int(c["swing_n"]), bool(c["include_range"]))

    thin = 0
    good = []
    for ev in events:
        vx = _vol_x(cb, ev["i"], int(c["vol_bars"]))
        ev["volume_x"] = None if vx is None else round(vx, 2)
        if c["min_volume_x"] and (vx is None or vx < c["min_volume_x"]):
            thin += 1
            continue
        good.append(ev)

    if setup != "level":
        H, L = swings(cb, int(c["swing_n"]))
        hs, ls = H, L
        res["trend"] = _trend(hs, ls)

    if not good:
        if thin:
            res["reason"] = "%d qırılma oldu, amma həcm %sx-dən aşağı idi" % (thin, c["min_volume_x"])
        elif setup == "level":
            gap = float(level) - last["c"]
            res["reason"] = "son close %.2f, səviyyə %.2f-dən %.2f %s" % (
                last["c"], float(level), abs(gap), "aşağıda" if gap >= 0 else "yuxarıda")
        else:
            res["reason"] = "%s hələ yoxdur (trend: %s, son close %.2f)" % (setup, res["trend"], last["c"])
        return res

    ev = good[0] if setup == "level" else good[-1]
    age = len(cb) - 1 - ev["i"]
    b = cb[ev["i"]]
    res["trigger"] = {
        "type": ev["type"], "level": ev["level"], "price": b["c"], "sl_level": ev["sl_level"],
        "sl_kind": ev["sl_kind"], "trend": ev["trend"], "volume_x": ev["volume_x"], "bars_ago": age,
        "bar_open_ts": b["t"], "close_time": _fmt(b["t"] + step),
    }
    if age <= int(c["max_age_bars"]) - 1:
        res.update(status="triggered", reason="%s: %s şamı %.2f səviyyəsini bağlanışla %s" % (
            ev["type"], _fmt(b["t"]), ev["level"], "keçdi" if setup != "sweep" else "sweep etdi və geri qayıtdı"))
    else:
        res.update(status="stale", reason="%s %d şam əvvəl olub (%s): gec giriş başqa trade-dir, siqnal yoxdur"
                   % (ev["type"], age, _fmt(b["t"] + step)))
    return res


def stop_rule(res):
    """exit_gold.plan_exit üçün SL qaydası: 'swing:X' / 'sweep:X', yoxdursa None (məs. level setup)."""
    t = res.get("trigger")
    if t and t.get("sl_kind") and t.get("sl_level") is not None:
        return "%s:%s" % (t["sl_kind"], t["sl_level"])
    return None


def describe(res):
    out = ["%s %s, %s şam" % (res["setup"].upper(), res["side"], "%d san" % res["step"])]
    if res.get("trend"):
        out.append("Trend: %s" % res["trend"])
    t = res["trigger"]
    if res["status"] == "triggered":
        out.append("TRIGGERED %s: %s, close %.2f, səviyyə %.2f%s" % (
            t["close_time"], t["type"], t["price"], t["level"],
            (", həcm %.2fx" % t["volume_x"]) if t.get("volume_x") else ""))
        if stop_rule(res):
            out.append("SL təklifi: %s" % stop_rule(res))
        out.append("Növbəti: SL və TP-ni exit_gold ilə GİRİŞDƏN ƏVVƏL təyin et. Heç nə göndərilmədi.")
    elif res["status"] == "stale":
        out.append("STALE: %s" % res["reason"])
    elif res["status"] == "no-data":
        out.append("NO DATA: %s" % res["reason"])
    else:
        out.append("WAITING: %s" % res["reason"])
    return out


if __name__ == "__main__":
    # Demo: sintetik şamlar (nümunə qiymətlər), uptrend + BOS
    def path(legs):
        pts = []
        for a, b, n in legs:
            for k in range(1, n + 1):
                pts.append(a + (b - a) * k / float(n))
        return pts

    closes = path([(4000, 4010, 5), (4010, 4004, 4), (4004, 4016, 5), (4016, 4010, 4), (4010, 4019, 3)])
    t0, step = 1700000100, 300
    bars, prev = [], 4000.0
    for i, c in enumerate(closes):
        bars.append({"t": t0 + i * step, "o": prev, "h": max(prev, c) + 0.3, "l": min(prev, c) - 0.3,
                     "c": c, "v": 100})
        prev = c
    now = _utc(bars[-1]["t"] + step + 1)
    res = evaluate(bars, now, "bos", "buy", step)
    print("\n".join(describe(res)))
