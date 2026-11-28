#!/usr/bin/env python3
"""bot.py v2 - qızıl/gümüş AI komanda botu.

  Siqnal rejimi (hər 5 dəq):  data -> entry_gold -> exit_gold -> size_gold -> risk_gold(PASS) ->
        6 analitik + 10 000 simulyasiya (timemachine_gold) + baş analitik -> Telegram
  Səhər analizi (--briefing): komanda bazara ümumi baxış, ssenari, təklif olunan plan
Heç bir əməliyyat açmır. Yalniz mesaj göndərir.

  python bot.py [--dry-run] [--test] [--force] [--briefing]
"""
import argparse
import datetime
import json
import os
import sys

import agents as AG
import alerts_gold as AL
import data
import entry_gold as EN
import exit_gold as EX
import llm as LLMmod
import market_data as MD
import news_gold as NW
import orderflow as OF
import risk_gold as RK
import scan_gold as SC
import size_gold as SZ

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_BOT = os.path.join(ROOT, "state", "bot.json")
STATE_SIG = os.path.join(ROOT, "state", "signals.json")
EVENTS = os.path.join(ROOT, "events.json")


def load_cfg():
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as fh:
        return json.load(fh)


def hm(text):
    h, m = text.split(":")
    return datetime.time(int(h), int(m))


def in_session(now, cfg):
    sess = cfg.get("sessions_utc", RK.DEFAULTS["sessions_utc"])
    t = now.time().replace(second=0, microsecond=0, tzinfo=None)
    return now.weekday() < 5 and any(hm(a) <= t < hm(b) for a, b in sess)


def score_signal(side, setup_type, ctx, news_caution):
    """Əsas (qayda) bal 0-100. Komanda rəyi bunu sonra ±20 dəyişir. Mənim yazdığım sadə heuristikadır."""
    want = "up" if side == "buy" else "down"
    s, why = 40, ["baza 40"]
    pts = {"BOS": 15, "SWEEP": 12, "CHoCH": 8, "BREAK": 5}.get(setup_type, 0)
    s += pts
    why.append("%s +%d" % (setup_type, pts))
    h1, m5 = ctx["tfs"].get("H1", {}), ctx["tfs"].get("M5", {})
    if h1.get("status") == "ok":
        if h1["trend"] == want:
            s += 20
            why.append("H1 trend uyğun +20")
        elif h1["trend"] != "range":
            s -= 15
            why.append("H1 trend əks -15")
    if m5.get("status") == "ok":
        if m5["trend"] == want:
            s += 10
            why.append("M5 trend uyğun +10")
        rsi = m5.get("rsi")
        if rsi is not None and ((side == "buy" and rsi < 70) or (side == "sell" and rsi > 30)):
            s += 5
            why.append("RSI normal +5")
        f = m5.get("fvg_buy" if side == "buy" else "fvg_sell")
        if f and f["status"] == "open":
            s += 5
            why.append("açıq FVG +5")
    if news_caution:
        s -= 20
        why.append("xəbər ehtiyatı -20")
    return max(0, min(100, s)), why


def strip(state):
    d = dict(state)
    d.pop("last_check", None)
    return d


# ---------------------------------------------------------------- əlavə data (hamısı opsional)

class Env:
    """Əlavə data yalnız lazım olanda çəkilir və cache olunur. Xəta olsa None qaytarır, bot davam edir."""

    def __init__(self, cfg, now):
        self.cfg, self.now, self.c = cfg, now, {}

    def _get(self, key, fn):
        if key not in self.c:
            try:
                self.c[key] = fn()
            except Exception as e:
                print("[data] %s alınmadı: %s" % (key, e))
                self.c[key] = None
        return self.c[key]

    def yahoo5(self, sym):
        return self._get("y5:" + sym, lambda: MD.yahoo_bars(sym, "5m", "60d"))

    def flow(self, sym):
        yb = self.yahoo5(sym)
        if not yb:
            return {"available": False, "reason": "Yahoo həcm datası alınmadı"}
        return OF.analyze(yb, self.now, 300)

    def macro(self):
        def f():
            dxy = [b["c"] for b in MD.yahoo_bars("DXY", "1d", "6mo")]
            y10 = [b["c"] for b in MD.yahoo_bars("US10Y", "1d", "6mo")]
            return SC.macro_context(dxy=dxy, us10y=y10, cfg=self.cfg)
        return self._get("macro", f) or {"gold_bias": "unknown", "note": "DXY/US10Y data alınmadı"}

    def fund(self):
        key = os.environ.get("FRED_API_KEY", "").strip()
        if not key:
            return {"note": "FRED_API_KEY yoxdur"}
        return self._get("fund", lambda: MD.fundamentals(key)) or {"note": "FRED alınmadı"}

    def news(self):
        def f():
            shown, events, flag, errs = NW.check(events_path=EVENTS, now=self.now, write_state=False)
            for e in errs:
                print("[news] %s" % e)
            return shown, events, flag
        r = self._get("news", f)
        if r:
            return r
        try:
            ev = NW.load_events(EVENTS)
        except Exception:
            ev = []
        return [], ev, {"caution": False, "high_impact_recent": 0, "in_blackout": False, "tags": [], "next_event": None}


def compact_ctx(ctx):
    tfs = {}
    for tf, x in ctx["tfs"].items():
        if x.get("status") != "ok":
            tfs[tf] = {"status": x.get("status"), "reason": x.get("reason")}
            continue
        tfs[tf] = {"status": "ok", "trend": x["trend"], "rsi": x["rsi"], "atr": x["atr"], "atr_pct": x["atr_pct"],
                   "close": x["close"], "setups": [(s["setup"], s["side"]) for s in x["setups"]],
                   "structure": [{"setup": s["setup"], "side": s["side"], "type": s["type"]} for s in x["structure"]],
                   "fvg_buy": x["fvg_buy"] and {k: x["fvg_buy"][k] for k in ("low", "high", "status", "in_zone")},
                   "fvg_sell": x["fvg_sell"] and {k: x["fvg_sell"][k] for k in ("low", "high", "status", "in_zone")}}
    return {"tfs": tfs, "mtf": ctx["mtf"]}


def news_facts(env):
    shown, events, flag = env.news()
    ups = NW.upcoming(events, env.now, 48, "medium")
    return {"headlines": [{"title": i["title"][:160], "tags": i["tags"], "impact": i["impact"],
                           "time": i["time"].isoformat() if i["time"] else None} for i in shown[:8]],
            "upcoming_events": [{"name": e["name"], "time": e["dt"].isoformat(), "impact": e["impact"]} for e in ups],
            "flag": flag}, flag


def build_mc(plan, entry_ts, setup, stop_override, yb, spread, cfg, step):
    """10 000 simulyasiya (timemachine_gold). Data və ya modul yoxdursa None."""
    try:
        import timemachine_gold as TM
    except ImportError:
        print("[mc] timemachine_gold.py tapılmadı")
        return None
    if not yb:
        return None
    plan2 = dict(plan, entry_ts=entry_ts, setup=setup, stop_override=stop_override)
    try:
        doc = TM.time_machine(yb, plan2, step, {"replays": cfg["mc_replays"], "horizon": cfg["mc_horizon"],
                                                "spread": spread or 0.0})
    except Exception as e:
        print("[mc] simulyasiya alınmadı: %s" % e)
        return None
    m, h = doc["mc"], doc["history"]
    lv = TM.lean(m)
    return {"replays": m["replays"], "p_target": m["p_target"], "p_stop": m["p_stop"], "p_neither": m["p_neither"],
            "p_green": m["p_green"], "avg_R": m["avg_R"], "r_at_target": m["r_at_target"],
            "lean": None if lv is None else round(lv[0], 3), "verdict": doc["verdict"], "notes": doc["verdict_notes"],
            "hist_n": h.get("triggered", 0), "hist_avg_R": h.get("avg_R") or 0.0,
            "hist_target": h.get("target"), "hist_stop": h.get("stop")}


def make_facts(env, sym, ctx, flow, plan, sz, rk, trigger, cfg):
    nf, flag = news_facts(env)
    macro, fund = env.macro(), env.fund()
    ee = {"plan": plan and {k: plan[k] for k in ("entry", "sl", "tp", "rr", "risk_distance", "sl_label", "tp_label")},
          "min_rr": cfg["min_rr"], "lots": sz and sz["lots"], "risk_usd": sz and sz["risk_usd"],
          "margin_usd": sz and sz["margin_usd"], "size_refusal": sz and sz["refusal"],
          "spread_assumed": cfg["assumed_spread"].get(sym), "risk_check": rk and {"verdict": rk["verdict"], "warnings": rk["warnings"], "info": rk["info"]},
          "trigger": trigger}
    facts = {"technical": compact_ctx(ctx), "entry_exit": ee, "news": nf, "dollar": {"macro": macro},
             "fundamental": {"fundamentals": fund, "macro": {"gold_bias": macro.get("gold_bias")},
                             "upcoming_events": nf["upcoming_events"], "news_tags": flag.get("tags")},
             "orderflow": flow}
    return facts, flag


# ---------------------------------------------------------------- səhər analizi

def briefing(cfg, env, llm, send, now, apikey):
    ETF, TTF = cfg["entry_tf"], cfg["trend_tf"]
    step = SC.TF_SECONDS[ETF]
    for sym in cfg["briefing_symbols"]:
        be = data.fetch_bars(sym, ETF, apikey, 300)
        bt = data.fetch_bars(sym, TTF, apikey, 150)
        ctx = SC.scan_symbol(sym, {ETF: be, TTF: bt}, now, cfg)
        closed = EN.closed_bars(be, now, step)
        last = closed[-1]["c"]
        flow = env.flow(sym)
        facts, flag = make_facts(env, sym, ctx, flow, None, None, None, None, cfg)
        pre = {n: AG.FALLBACK[n](facts[n], None) for n in AG.ROLES}
        net = AG.vote(pre, None, cfg["team"].get("weights"))
        side = "buy" if net >= 0.15 else "sell" if net <= -0.15 else None
        plan = sz = mc = None
        spread = cfg["assumed_spread"].get(sym)
        if side:
            try:
                plan, _ = EX.plan_exit(sym, side, last, cfg["stop_fallback"], cfg["target"], closed, cfg, spread, now)
                sz = SZ.size_trade(dict(plan), cfg, live_price=be[-1]["c"])
                mc = build_mc(plan, closed[-1]["t"], "bos", cfg["stop_fallback"], env.yahoo5(sym), spread, cfg, step)
                facts["entry_exit"].update({"plan": {k: plan[k] for k in ("entry", "sl", "tp", "rr", "risk_distance", "sl_label", "tp_label")},
                                            "lots": sz["lots"], "risk_usd": sz["risk_usd"], "size_refusal": sz["refusal"]})
            except (EX.PlanError, SZ.SizeError) as e:
                print("[brief] plan qurulmadı: %s" % e)
                plan = sz = None
                side = None
        h24 = bt[-24:]
        facts["entry_exit"]["levels"] = {"last": last, "high_24h": max(b["h"] for b in h24), "low_24h": min(b["l"] for b in h24)}
        pack = {"now": now.isoformat(), "symbol": sym, "side": side, "plan": facts["entry_exit"]["plan"],
                "facts": facts, "mc": mc, "base_score": None}
        team = AG.run_team(pack, cfg, llm)
        L = ["🌅 %s SƏHƏR ANALİZİ (%s)" % (sym, AL.fmt_time(now)), "",
             "Qiymət: %.2f | 24 saat: %.2f - %.2f" % (last, facts["entry_exit"]["levels"]["low_24h"], facts["entry_exit"]["levels"]["high_24h"])]
        L.append(AG.format_team(team, mc, llm is not None))
        if plan and team["master"]["decision"] != "SKIP":
            L += ["", "📌 Təklif olunan plan (siqnal DEYİL, qiymət həmin səviyyəyə gəlsə nəzərə al):",
                  "%s giriş %.2f, SL %.2f, TP %.2f, RR %.2f, lot %.2f (risk $%.2f)" % (
                      side.upper(), plan["entry"], plan["sl"], plan["tp"], plan["rr"], sz["lots"], sz["risk_usd"])]
        L += ["", "Proqnoz zəmanət deyil. Maliyyə məsləhəti deyil."]
        send("\n".join(L))


# ---------------------------------------------------------------- əsas

def main(argv=None):
    ap = argparse.ArgumentParser()
    for f in ("--dry-run", "--test", "--force", "--briefing"):
        ap.add_argument(f, action="store_true")
    a = ap.parse_args(argv)
    AL.load_env(os.path.join(ROOT, ".env"))
    cfg = load_cfg()
    now = AL.utc_now()
    apikey = os.environ.get("TWELVEDATA_API_KEY", "").strip()
    gkey = os.environ.get("GEMINI_API_KEY", "").strip()
    lc = cfg["llm"]
    llm = LLMmod.LLM(gkey, lc["models"], lc["gap_sec"], lc["max_calls"]) if gkey else None

    token = chat = None
    if not a.dry_run:
        token, chat = AL.credentials()

    def send(text):
        AL.send_message(token, chat, text, dry_run=a.dry_run)

    if a.test:
        print("Telegram bot:", AL.check_telegram(token))
        send("✅ Qızıl botu qoşuldu. Test mesajıdır.")
        if not apikey:
            print("TWELVEDATA_API_KEY yoxdur")
            return 1
        b = data.fetch_bars("XAUUSD", cfg["entry_tf"], apikey, 20)
        print("Twelve Data işləyir: %d şam, son close %.2f" % (len(b), b[-1]["c"]))
        env = Env(cfg, now)
        yb = env.yahoo5("XAUUSD")
        print("Yahoo (həcm/MC/order flow): %s" % ("işləyir, %d şam" % len(yb) if yb else "İŞLƏMİR"))
        print("DXY/US10Y: %s" % env.macro().get("gold_bias"))
        print("FRED: %s" % ("var" if "real_yield_10y" in env.fund() else "yoxdur/alınmadı"))
        if llm:
            r = llm.ask_json("JSON qaytar.", 'Yalnız {"ok": true} qaytar.')
            print("Gemini AI: %s %s" % ("işləyir" if r else "İŞLƏMİR", llm.errors[-3:]))
        else:
            print("GEMINI_API_KEY yoxdur: AI olmadan qayda rejimi")
        return 0

    ok, why = AL.gold_market_open(now, cfg)
    if not ok and not a.force:
        print("Bazar bağlıdır: %s" % why)
        return 0
    if not apikey:
        print("TWELVEDATA_API_KEY yoxdur", file=sys.stderr)
        return 1
    env = Env(cfg, now)

    if a.briefing:
        try:
            briefing(cfg, env, llm, send, now, apikey)
        except data.DataError as e:
            print("DATA XƏTASI: %s" % e, file=sys.stderr)
            return 1
        return 0

    state = AL.read_json(STATE_BOT, {})
    before = json.dumps(strip(state), sort_keys=True)
    rules = state.get("rules", [])
    sess = in_session(now, cfg)
    if not sess and not rules and not a.force:
        print("Sessiyadan kənar və izlənən siqnal yoxdur: %s UTC" % now.strftime("%H:%M"))
        return 0

    ETF, TTF = cfg["entry_tf"], cfg["trend_tf"]
    tfs = [ETF] + ([TTF] if sess or a.force else [])
    bars = {}
    try:
        for sym in cfg["symbols"]:
            bars[sym] = {tf: data.fetch_bars(sym, tf, apikey, 300 if tf == ETF else 150) for tf in tfs}
    except data.DataError as e:
        print("DATA XƏTASI: %s" % e, file=sys.stderr)
        return 1
    step = SC.TF_SECONDS[ETF]
    prices = {s: bars[s][ETF][-1]["c"] for s in bars}

    rings, live, state = AL.check_rules(rules, prices, now, state, cfg)
    state["rules"] = live
    for r in rings:
        send("%s %s" % ({"sl": "🛑", "tp": "🎯"}.get(r["outcome"], "🔔"), r["message"]))

    if sess or a.force:
        _, events, flag0 = env.news()
        rcfg = dict(cfg, blackouts_utc=NW.blackouts_from_events(events))
        hist = RK.load_history(STATE_SIG)
        for sym in cfg["symbols"]:
            ctx = SC.scan_symbol(sym, bars[sym], now, cfg)
            eb = bars[sym][ETF]
            for setup in cfg["setups"]:
                for side in ("buy", "sell"):
                    res = EN.evaluate(eb, now, setup, side, step, cfg={"max_age_bars": cfg["max_age_bars"]})
                    if res["status"] != "triggered":
                        continue
                    t = res["trigger"]
                    key = "%s-%s-%s" % (sym, side, t["bar_open_ts"])
                    if AL.already_sent(state, key):
                        continue
                    closed = EN.closed_bars(eb, now, step)
                    spread = cfg["assumed_spread"].get(sym)
                    try:
                        plan, _ = EX.plan_exit(sym, side, t["price"], EN.stop_rule(res) or cfg["stop_fallback"],
                                               cfg["target"], closed, cfg, spread, now)
                    except EX.PlanError as e:
                        print("[%s %s %s] plan rədd: %s" % (sym, side, setup, e))
                        continue
                    score, why_s = score_signal(side, t["type"], ctx, flag0.get("caution"))
                    sig = dict(plan, score=score, spread=spread, bar_open_ts=t["bar_open_ts"])
                    try:
                        sz = SZ.size_trade(sig, cfg, live_price=prices[sym])
                    except SZ.SizeError as e:
                        print("[%s %s] ölçü xətası: %s" % (sym, side, e))
                        continue
                    if sz["refusal"]:
                        print("[%s %s] lot imtinası: %s" % (sym, side, sz["refusal"]))
                        continue
                    rk = RK.check_signal(sig, rcfg, hist, now)
                    if rk["verdict"] != "PASS":
                        print("[%s %s %s] BLOCK (bal %d): %s" % (sym, side, t["type"], score, "; ".join(rk["reasons"])))
                        continue

                    # ---- komanda mərhələsi (yalnız risk PASS olandan sonra: AI limitini qənaət edir)
                    trig = {"type": t["type"], "level": t["level"], "trend": t["trend"], "setup": setup}
                    flow = env.flow(sym)
                    facts, flag = make_facts(env, sym, ctx, flow, plan, sz, rk, trig, cfg)
                    mc = build_mc(plan, t["bar_open_ts"], setup, None, env.yahoo5(sym), spread, cfg, step)
                    pack = {"now": now.isoformat(), "symbol": sym, "side": side, "plan": facts["entry_exit"]["plan"],
                            "facts": facts, "mc": mc, "base_score": score}
                    team = AG.run_team(pack, cfg, llm)
                    final = team["final_score"]
                    AL.mark_sent(state, key, now) if not a.dry_run else None   # təkrar analiz olmasın
                    m = team["master"]
                    if m["decision"] != "TAKE" or final < cfg["min_score"]:
                        print("[%s %s %s] komanda rədd etdi: bal %d, qərar %s, %s" % (
                            sym, side, t["type"], final, m["decision"], m["reasoning"]))
                        continue
                    sig["score"] = final
                    msg = AL.format_signal(sig, now, lots=sz["lots"], risk_usd=sz["risk_usd"], margin_usd=sz["margin_usd"],
                                           score=final, setup="%s (%s)" % (t["type"], ETF), spread=spread)
                    if sz["note"]:
                        msg += "\n\nQeyd: " + sz["note"]
                    msg += "\n" + AG.format_team(team, mc, llm is not None)
                    send(msg)
                    print("SİQNAL göndərildi: %s %s bal %d (%s)" % (sym, side, final, ", ".join(why_s)))
                    if not a.dry_run:
                        RK.record(STATE_SIG, sig, rk, now)
                        hist = RK.load_history(STATE_SIG)
                        state["rules"] = state.get("rules", []) + AL.rules_from_signal(sig, now)

    state.pop("last_check", None)
    if not a.dry_run and json.dumps(state, sort_keys=True) != before:
        AL.write_json(STATE_BOT, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
