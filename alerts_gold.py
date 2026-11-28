#!/usr/bin/env python3
"""alerts_gold.py - Telegram siqnal göndərişi və qiymət xəbərdarlıqları (trader-alerts/alerts.py-dan uyğunlaşdırılıb).

Yalniz standart kitabxana. Şəbəkə YALNIZ api.telegram.org-a gedir (Yahoo/Stooq/NYSE kodu silindi;
qiymətləri MT5-dən sən ötürürsən). Heç bir əməliyyat açmır, yalniz mesaj göndərir.

Hissələr:
  1. Telegram:  send_message, check_telegram, credentials, load_env  (token .env / mühit dəyişənindən)
  2. Mesaj:     format_signal (Azərbaycan dilində, UTC + Bakı vaxtı)
  3. Qaydalar:  above / below / pct_move / time. Siqnaldan SL və TP izləyici qaydaları yaradılır
                (rules_from_signal), qiymət çatanda BİR DƏFƏ zəng çalır, nəticə (sl / tp) qaytarılır.
  4. Dedupe:    already_sent / mark_sent (eyni şam üçün siqnal iki dəfə getməsin)

TƏHLÜKƏSİZLİK: bot token və chat id KODDA və GitHub-da OLMAMALIDIR. .env faylında saxla,
.env-i .gitignore-a əlavə et. Xəta mesajlarında token gizlədilir (***).

Qiymətlər: {"XAUUSD": 4050.12} və ya {"XAUUSD": {"bid": 4050.12, "ask": 4050.42}}.
side="sell" qaydaları ask-a, qalanı bid-ə baxır (buy-u bid ilə bağlayırsan, sell-i ask ilə).
"""

import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API = "https://api.telegram.org/bot%s/%s"
BAKU = datetime.timedelta(hours=4)          # Bakı = UTC+4
MAX_LEN = 4000                              # Telegram limiti 4096
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
TOKEN_RE = re.compile(r"^\d{6,}:[A-Za-z0-9_-]{30,}$")
CHAT_RE = re.compile(r"^(-?\d+|@[A-Za-z0-9_]{4,})$")
DEFAULTS = {
    "week_open_utc": "22:00",       # Bazar günü bu saatdan açılır (broker-dən yoxla)
    "week_close_utc": "21:55",      # Cümə günü bu saatdan bağlanır (broker-dən yoxla)
    "daily_break_utc": None,        # məs. ("21:55", "22:05"), gecə yarısını keçməyən fasilə
}
_urlopen = urllib.request.urlopen           # testlər bunları əvəz edir
_sleep = time.sleep


class AlertError(Exception):
    pass


# ---------------------------------------------------------------- vaxt

def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text):
    dt = datetime.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def fmt_time(dt):
    u = dt.astimezone(datetime.timezone.utc)
    return "%s UTC (Bakı %s)" % (u.strftime("%H:%M"), (u + BAKU).strftime("%H:%M"))


def _hhmm(text):
    m = HHMM.match(str(text or "").strip())
    if not m:
        raise AlertError("vaxt HH:MM formatında olmalıdır (UTC), gəldi %r" % text)
    return datetime.time(int(m.group(1)), int(m.group(2)))


def gold_market_open(now, cfg=None):
    """(açıqdır, səbəb). Sadə qayda: şənbə bağlı, bazar açılışına qədər, cümə bağlanışından sonra."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    wd, t = now.weekday(), now.time().replace(second=0, microsecond=0, tzinfo=None)
    if wd == 5:
        return False, "şənbə: bazar bağlıdır"
    if wd == 6 and t < _hhmm(c["week_open_utc"]):
        return False, "həftə hələ açılmayıb"
    if wd == 4 and t >= _hhmm(c["week_close_utc"]):
        return False, "həftə bağlanıb"
    br = c.get("daily_break_utc")
    if br and _hhmm(br[0]) <= t < _hhmm(br[1]):
        return False, "gündəlik fasilə"
    return True, "açıq"


# ---------------------------------------------------------------- Telegram

def _redact(text, token):
    return str(text).replace(token, "***") if token else str(text)


def load_env(path=".env"):
    """KEY=VALUE sətirlərini oxuyub mühitə qoyur (artıq təyin olunmuşu pozmur)."""
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip().strip('"').strip("'")
            os.environ.setdefault(k.strip(), v)
    return True


def credentials(env=None):
    env = os.environ if env is None else env
    token, chat = env.get("TELEGRAM_BOT_TOKEN", "").strip(), env.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        raise AlertError("TELEGRAM_BOT_TOKEN və TELEGRAM_CHAT_ID lazımdır (.env faylında və ya mühit dəyişənində)")
    if not TOKEN_RE.match(token):
        raise AlertError("TELEGRAM_BOT_TOKEN formatı səhvdir (nümunə: 123456789:AAH...): BotFather-dən yenidən kopyala")
    if not CHAT_RE.match(chat):
        raise AlertError("TELEGRAM_CHAT_ID ədəd (məs. 123456789 və ya -100123...) və ya @kanal olmalıdır")
    return token, chat


def _post(method, token, payload, timeout=20):
    """(HTTP kodu, JSON). Token heç vaxt xəta mətninə düşmür."""
    req = urllib.request.Request(API % (token, method), data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with _urlopen(req, timeout=timeout) as r:
            code, body = 200, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        finally:
            try:
                e.close()
            except Exception:
                pass
    except urllib.error.URLError as e:
        raise AlertError("Telegram-a qoşulmaq olmadı: %s" % _redact(e.reason, token))
    except OSError as e:
        raise AlertError("şəbəkə xətası: %s" % _redact(e, token))
    try:
        return code, json.loads(body)
    except ValueError:
        raise AlertError("Telegram HTTP %d cavab verdi, amma JSON deyil" % code)


def _chunks(text, limit=MAX_LEN):
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:                      # tək sətir limiti keçirsə kəs
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit and cur:
            out.append(cur)
            cur = line
        else:
            cur = line if not cur else cur + "\n" + line
    if cur:
        out.append(cur)
    return out or [""]


def send_message(token, chat_id, text, dry_run=False):
    """Mətni göndərir (düz mətn, parse_mode yoxdur). Qaytarır mesaj id-ləri. 429-da bir dəfə gözləyib təkrarlayır."""
    ids = []
    for part in _chunks(text):
        if dry_run:
            print("[DRY-RUN -> Telegram]\n" + part)
            continue
        payload = {"chat_id": chat_id, "text": part, "disable_web_page_preview": True}
        code, j = _post("sendMessage", token, payload)
        if code == 429:
            wait = min(int((j.get("parameters") or {}).get("retry_after", 3)), 30)
            _sleep(wait + 1)
            code, j = _post("sendMessage", token, payload)
        if not j.get("ok"):
            raise AlertError("Telegram rədd etdi (HTTP %d): %s" % (code, _redact(j.get("description", "naməlum"), token)))
        ids.append(j["result"]["message_id"])
    return ids


def check_telegram(token):
    """Token düzgündürmü (getMe). Qaytarır bot adı."""
    code, j = _post("getMe", token, {})
    if not j.get("ok"):
        raise AlertError("token qəbul edilmədi (HTTP %d): %s" % (code, _redact(j.get("description", ""), token)))
    return "@%s" % j["result"].get("username", "?")


# ---------------------------------------------------------------- siqnal mesajı

def format_signal(sig, now=None, lots=None, risk_usd=None, margin_usd=None, score=None, setup=None,
                  verdict=None, spread=None):
    buy = sig["side"] == "buy"
    dist = abs(sig["entry"] - sig["sl"])
    rr = sig.get("rr") or abs(sig["tp"] - sig["entry"]) / dist
    L = ["%s %s %s SİQNALI" % ("🟢" if buy else "🔴", sig["symbol"], sig["side"].upper()), "",
         "Giriş:  %.2f" % sig["entry"],
         "SL:     %.2f  (məsafə %.2f)" % (sig["sl"], dist),
         "TP:     %.2f  (RR %.2f)" % (sig["tp"], rr)]
    if lots is not None:
        extra = []
        if risk_usd is not None:
            extra.append("risk $%.2f" % risk_usd)
        if margin_usd is not None:
            extra.append("margin $%.2f" % margin_usd)
        L.append("Lot:    %.2f%s" % (lots, ("  (" + ", ".join(extra) + ")") if extra else ""))
    if score is not None:
        L.append("Bal:    %s/100" % ("%g" % score))
    if setup:
        L.append("Setup:  %s" % setup)
    if spread is not None:
        L.append("Spread: %.2f" % spread)
    L.append("Vaxt:   %s" % fmt_time(now or utc_now()))
    if verdict:
        L += ["", "Simulyasiya: " + verdict]
    L += ["", "Bu siqnaldır: əməliyyat avtomatik açılmır. Qərar və risk səndədir. Maliyyə məsləhəti deyil."]
    return "\n".join(L)


# ---------------------------------------------------------------- dedupe

def signal_key(sig):
    return "%s-%s-%s" % (sig["symbol"].upper(), sig["side"], sig.get("bar_open_ts") or round(float(sig["entry"]), 2))


def already_sent(state, key):
    return key in (state or {}).get("sent", {})


def mark_sent(state, key, now):
    state.setdefault("sent", {})[key] = iso(now)
    cutoff = now - datetime.timedelta(days=7)               # köhnələri sil
    state["sent"] = {k: v for k, v in state["sent"].items() if parse_utc(v) >= cutoff}
    return state


# ---------------------------------------------------------------- qaydalar

TYPES = {"above", "below", "pct_move", "time"}


def validate(rule):
    rid, t = rule.get("id"), rule.get("type")
    if not rid:
        raise AlertError("qaydanın id-si yoxdur")
    if t not in TYPES:
        raise AlertError("qayda %s: naməlum tip %r" % (rid, t))
    if t != "time" and not rule.get("symbol"):
        raise AlertError("qayda %s üçün symbol lazımdır" % rid)
    if t in ("above", "below") and not isinstance(rule.get("price"), (int, float)):
        raise AlertError("qayda %s üçün ədədi price lazımdır" % rid)
    if t == "pct_move" and not all(isinstance(rule.get(k), (int, float)) for k in ("pct", "ref")):
        raise AlertError("qayda %s üçün pct və ref (ədəd) lazımdır" % rid)
    if t == "time":
        _hhmm(rule.get("at"))
    if rule.get("side") not in (None, "buy", "sell"):
        raise AlertError("qayda %s: side buy və ya sell olmalıdır" % rid)


def active(rule, now):
    if rule.get("expires") and now > parse_utc(rule["expires"]):
        return False
    return not rule.get("date") or str(rule["date"]) == now.date().isoformat()


def _px(prices, sym, side):
    v = prices.get(sym)
    if isinstance(v, dict):
        if side == "sell" and v.get("ask") is not None:
            return float(v["ask"])
        return float(v["bid"]) if v.get("bid") is not None else None
    return float(v) if v is not None else None


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


def evaluate(rules, prices, now, state=None, cfg=None, only_when_open=True):
    """Təmiz funksiya. Qaytarır (rings, yeni_state). Hər ring: {id, symbol, kind, outcome, message}."""
    state = json.loads(json.dumps(state or {}))
    rung = state.setdefault("rung", {})
    stamp, today = iso(now), now.date().isoformat()
    is_open, _ = gold_market_open(now, cfg)
    rings = []
    for r in rules:
        validate(r)
        rid, typ = r["id"], r["type"]
        if not active(r, now):
            continue
        if typ == "time":
            if now.time().replace(tzinfo=None) >= _hhmm(r["at"]) and (rung.get(rid) or "")[:10] != today:
                rings.append({"id": rid, "symbol": str(r.get("symbol", "")).upper(), "kind": "time", "outcome": None,
                              "message": "%s: indi %s (təyin olunub %s UTC)." % (
                                  (r.get("label") or "Vaxt xəbərdarlığı"), fmt_time(now), r["at"])})
                rung[rid] = stamp
            continue
        if only_when_open and not is_open:
            continue                                         # bazar bağlıdır: qiymət köhnədir
        sym = r["symbol"].upper()
        p = _px(prices, sym, r.get("side"))
        if p is None:
            continue
        if typ in ("above", "below"):
            hit = p >= r["price"] if typ == "above" else p <= r["price"]
            if hit and rid not in rung:
                kind = r.get("kind") or "level"
                outcome = {"stop": "sl", "target": "tp"}.get(kind)
                word = {"stop": "SL səviyyəsinə", "target": "TP səviyyəsinə"}.get(kind, "səviyyəsinə")
                rings.append({"id": rid, "symbol": sym, "kind": kind, "outcome": outcome,
                              "message": "%s %s çatdı: qiymət %.2f, səviyyə %s%s." % (
                                  sym, word, p, _n(r["price"]), (" " + r["note"]) if r.get("note") else "")})
                rung[rid] = stamp
            elif not hit and rid in rung and r.get("rearm"):
                del rung[rid]
        else:  # pct_move
            move = 100.0 * (p / float(r["ref"]) - 1)
            want = r.get("direction")
            hit = abs(move) >= r["pct"] and (not want or (want == "up") == (move > 0))
            if hit and (rung.get(rid) or "")[:10] != today:
                rings.append({"id": rid, "symbol": sym, "kind": "pct_move", "outcome": None,
                              "message": "%s %+.2f%% hərəkət etdi: %.2f (ref %.2f)." % (sym, move, p, float(r["ref"]))})
                rung[rid] = stamp
    state["last_check"] = stamp
    return rings, state


def rules_from_signal(sig, now, hours=8):
    """Siqnaldan SL və TP izləyiciləri. Eyni qrupdan biri çalanda o biri silinir (settle)."""
    sym, side = sig["symbol"].upper(), sig["side"]
    buy = side == "buy"
    group = "%s-%s-%s" % (sym.lower(), side, sig.get("bar_open_ts") or int(now.timestamp()))
    exp = iso(now + datetime.timedelta(hours=hours))
    base = {"group": group, "symbol": sym, "side": side, "expires": exp}
    return [dict(base, id=group + "-sl", type="below" if buy else "above", kind="stop", price=float(sig["sl"]),
                 note="(siqnal SL)"),
            dict(base, id=group + "-tp", type="above" if buy else "below", kind="target", price=float(sig["tp"]),
                 note="(siqnal TP)")]


def settle(rules, rings):
    """SL və ya TP çalıbsa, eyni siqnalın qalan qaydalarını sil. Müddəti keçənləri də atır."""
    done = {r["group"] for r in rules if r.get("group") and any(
        x["id"] == r["id"] and x["outcome"] for x in rings)}
    return [r for r in rules if r.get("group") not in done]


def check_rules(rules, prices, now, state=None, cfg=None):
    """evaluate + settle. Qaytarır (rings, qalan_qaydalar, state). Müddəti keçmiş qaydalar silinir."""
    rings, state = evaluate(rules, prices, now, state, cfg)
    live = [r for r in settle(rules, rings) if not (r.get("expires") and now > parse_utc(r["expires"]))]
    return rings, live, state


# ---------------------------------------------------------------- fayllar

def read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise AlertError("%s düzgün JSON deyil: %s" % (path, e))


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- CLI (quraşdırma yoxlaması)

def main(argv=None):
    ap = argparse.ArgumentParser(description="Telegram siqnal göndərişi (alerts_gold).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("check-telegram", help="token və chat id-ni yoxla (test mesajı göndərir)")
    p.add_argument("--env", default=".env")
    p = sub.add_parser("demo", help="nümunə siqnal mesajı (göndərmir, çap edir)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "check-telegram":
            load_env(a.env)
            token, chat = credentials()
            print("Bot tapıldı: %s" % check_telegram(token))
            send_message(token, chat, "✅ Qızıl botu qoşuldu. Bu test mesajıdır.")
            print("Test mesajı göndərildi. Telegram-a bax.")
            return 0
        if a.cmd == "demo":
            sig = {"symbol": "XAUUSD", "side": "buy", "entry": 4051.27, "sl": 4045.27, "tp": 4063.27, "rr": 2.0}
            print(format_signal(sig, lots=0.06, risk_usd=36.0, margin_usd=243.0, score=85, setup="BOS (swing)",
                                verdict="Başabaş yaxınlığında: target əvvəl 30.1 %, stop əvvəl 52.3 %.", spread=0.3))
            return 0
        ap.print_help()
        return 1
    except AlertError as e:
        print("alerts_gold.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
