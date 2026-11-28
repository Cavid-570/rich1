#!/usr/bin/env python3
"""news_gold.py - qızıl/gümüş xəbər monitoru və iqtisadi hadisə pəncərələri (trader-news/news.py-dan uyğunlaşdırılıb).

Yalniz standart kitabxana. Şəbəkə yalniz sənin verdiyin RSS/Atom ünvanlarına gedir (feeds).
Heç nə göndərmir, heç bir əməliyyat açmır.

Orijinaldan fərq: SEC 8-K və səhm ticker-ləri atıldı (qızıl üçün mənasızdır). Əvəzinə:
  1. Başlıqlar: RSS/Atom, qızıl üçün etiketlər (fed, inflation, jobs, dollar, yields, geopolitics, tariffs,
     central_banks, ...) və təsir səviyyəsi (high / medium / low). Hər xəbər BİR DƏFƏ göstərilir (30 gün yaddaş).
  2. Hadisələr: FOMC, CPI, NFP kimi vaxtı əvvəlcədən bəlli hadisələr sənin events.json faylından oxunur.
     blackouts_from_events() onları risk_gold-un blackouts_utc formatına çevirir: hadisədən 30 dəq əvvəl və
     30 dəq sonra siqnal bloklanır.
  3. news_flag(): bal sistemi üçün xülasə (son saatda yüksək təsirli başlıq varmı, növbəti hadisəyə nə qədər qalıb,
     blackout-dadırmı).

events.json (UTC vaxtı, sən doldurursan, tarixləri iqtisadi təqvimdən yoxla):
  [{"name": "CPI", "time": "2026-12-10 13:30", "impact": "high"},
   {"name": "FOMC qərarı", "time": "2026-12-09 19:00", "impact": "high"}]
Yuxarıdakılar NÜMUNƏDİR, real tarixlər kimi qəbul etmə.

TƏHLÜKƏSİZLİK: XML-də DOCTYPE/ENTITY varsa rədd edilir (entity-bomb qorunması), cavab ölçüsü 2 MB ilə
məhdudlaşdırılıb, User-Agent-də şəxsi məlumat yoxdur.

Defolt RSS ünvanı (Yahoo Finance, GC=F) real endpoint-də SINANMAYIB: mənim mühitimdə internet yoxdur. İşləmirsə
başqa RSS ünvanını feeds-ə əlavə et. Başlıqlar fakt deyil, mənbəni aç.
"""

import datetime
import email.utils
import gzip
import hashlib
import html
import io
import json
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

BAKU = datetime.timedelta(hours=4)
MAX_BYTES = 2000000
KEEP_DAYS = 30
UA = "Mozilla/5.0 (compatible; gold-signal-bot/1.0)"
DEFAULT_FEEDS = [
    {"name": "Yahoo Finance: GC=F",
     "url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s=GC%3DF&region=US&lang=en-US"},
]
IMPACT = {"low": 0, "medium": 1, "high": 2}
TAGS = [
    ("fed", r"\bFed\b|\bFederal Reserve\b|\bFOMC\b|\bPowell\b|rate (?:cuts?|hikes?|decision)|interest rates?", "high"),
    ("inflation", r"\bCPI\b|\bPCE\b|\bPPI\b|\binflation\b", "high"),
    ("jobs", r"\bnon-?farm\b|\bNFP\b|\bpayrolls?\b|\bjobs report\b|\bunemployment\b|jobless claims", "high"),
    ("geopolitics", r"\bwar\b|\bmissiles?\b|\bsanctions?\b|\bceasefire\b|\bescalat|\binvasion\b|\bairstrikes?\b"
                    r"|\battack(?:s|ed)?\b", "high"),
    ("dollar", r"\bdollar\b|\bDXY\b|\bgreenback\b", "medium"),
    ("yields", r"\byields?\b|\bTreasur(?:y|ies)\b", "medium"),
    ("tariffs", r"\btariffs?\b|\btrade war\b", "medium"),
    ("central_banks", r"central banks?\b[^.]*\b(?:buy|buying|purchases?|reserves)|gold reserves|\bPBoC\b", "medium"),
    ("safe_haven", r"safe[- ]haven|risk[- ]off|flight to safety", "medium"),
    ("etf_flows", r"\bETF\b[^.]*\b(?:inflows?|outflows?|holdings)|\bSPDR\b|\bGLD\b", "low"),
    ("gold", r"\bgold\b|\bbullion\b|\bXAU\b", "low"),
    ("silver", r"\bsilver\b|\bXAG\b", "low"),
]
NOTE = "Başlıqlar fakt deyil, ipucudur: mənbəni aç. Maliyyə məsləhəti deyil."


class NewsError(Exception):
    pass


# ---------------------------------------------------------------- vaxt

def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def fmt_time(dt):
    u = dt.astimezone(datetime.timezone.utc)
    return "%s %s UTC (Bakı %s)" % (u.strftime("%m-%d"), u.strftime("%H:%M"), (u + BAKU).strftime("%H:%M"))


def parse_time(value):
    """RFC 822 (RSS) və ya ISO 8601 (Atom) -> aware UTC datetime, ya da None."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.astimezone(datetime.timezone.utc)


# ---------------------------------------------------------------- şəbəkə və parsinq

def fetch(url, opener=None, timeout=30):
    """Cavabın baytları (2 MB-dan çox olarsa rədd). gzip dəstəklənir, açılmış ölçü də məhdudlaşdırılır."""
    opener = opener or urllib.request.urlopen
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    try:
        with opener(req, timeout=timeout) as r:
            data = r.read(MAX_BYTES + 1)
            gz = r.headers.get("Content-Encoding") == "gzip" if getattr(r, "headers", None) else False
    except urllib.error.HTTPError as e:
        raise NewsError("HTTP %d: %s" % (e.code, url.split("?")[0]))
    except urllib.error.URLError as e:
        raise NewsError("qoşulmaq olmadı %s: %s" % (url.split("?")[0], e.reason))
    except OSError as e:
        raise NewsError("şəbəkə xətası: %s" % e)
    if len(data) > MAX_BYTES:
        raise NewsError("cavab çox böyükdür (>%d bayt): %s" % (MAX_BYTES, url.split("?")[0]))
    if gz:
        try:
            data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_BYTES + 1)
        except OSError:
            raise NewsError("gzip cavabı pozulub: %s" % url.split("?")[0])
        if len(data) > MAX_BYTES:
            raise NewsError("açılmış cavab çox böyükdür: %s" % url.split("?")[0])
    return data


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _text(el, name):
    for c in el.iter():
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def _clean(text):
    return html.unescape(re.sub(r"<[^>]+>", " ", text or "")).strip()


def parse_feed(data, source):
    """RSS (<item>) və Atom (<entry>) -> xəbər siyahısı. DOCTYPE/ENTITY rədd edilir."""
    if re.search(br"<!(?:doctype|entity)", data, re.I):
        raise NewsError("XML-də DOCTYPE/ENTITY var: təhlükəsizlik üçün rədd edildi (%s)" % source)
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise NewsError("%s düzgün XML deyil: %s" % (source, e))
    out = []
    for el in root.iter():
        kind = _local(el.tag)
        if kind not in ("item", "entry"):
            continue
        link = _text(el, "link")
        if not link:
            for c in el.iter():
                if _local(c.tag) == "link" and c.get("href"):
                    link = c.get("href")
                    break
        guid = _text(el, "guid") or _text(el, "id") or link
        when = parse_time(_text(el, "pubDate") or _text(el, "updated") or _text(el, "published"))
        out.append({"id": "feed:" + guid, "source": source, "title": _clean(_text(el, "title")),
                    "summary": _clean(_text(el, "description") or _text(el, "summary")),
                    "link": link, "time": when})
    return out


def collect(feeds, opener=None, errors=None):
    errors = [] if errors is None else errors
    items = []
    for f in feeds:
        try:
            items += parse_feed(fetch(f["url"], opener), f["name"])
        except NewsError as e:
            errors.append("%s: %s" % (f["name"], e))
    return items


# ---------------------------------------------------------------- etiket, dedupe, yaddaş

def tag(items):
    """Hər xəbərə qızıl üçün etiketlər və təsir səviyyəsi (high/medium/low) əlavə edir."""
    for it in items:
        hay = "%s %s" % (it["title"], it.get("summary") or "")
        tags, level = [], "low"
        for label, rx, impact in TAGS:
            if re.search(rx, hay, re.I):
                tags.append(label)
                if IMPACT[impact] > IMPACT[level]:
                    level = impact
        it["tags"], it["impact"] = tags, level
    return items


def dedupe(items):
    """Bir xəbər bir dəfə: eyni id, eyni link, ya da eyni gündə eyni başlıq."""
    seen, out = set(), []
    for it in items:
        keys = [it["id"], it["link"], "%s|%s" % (re.sub(r"\W+", " ", it["title"].lower()).strip(),
                                                it["time"].date() if it["time"] else "")]
        if any(k and k in seen for k in keys):
            continue
        seen.update(k for k in keys if k)
        out.append(it)
    return out


def fingerprint(it):
    return hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16]


def select(items, state, now, hours=24, show_all=False, min_impact="low"):
    """Pəncərədəki xəbərlər; show_all olmasa yalniz görünməmişlər. Ən təzəsi birinci."""
    seen = state.setdefault("seen", {})
    cutoff, ahead = now - datetime.timedelta(hours=hours), now + datetime.timedelta(minutes=10)
    out = []
    for it in items:
        if it["time"] is not None and (it["time"] < cutoff or it["time"] > ahead):
            continue
        if IMPACT[it["impact"]] < IMPACT[min_impact]:
            continue
        it["new"] = fingerprint(it) not in seen
        if it["new"] or show_all:
            out.append(it)
    out.sort(key=lambda i: (IMPACT[i["impact"]], i["time"] or now), reverse=True)
    return out


def remember(items, state, now):
    seen = state.setdefault("seen", {})
    stamp = now.isoformat()
    for it in items:
        seen.setdefault(fingerprint(it), stamp)
    cutoff = (now - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = stamp


# ---------------------------------------------------------------- hadisələr və blackout

def load_events(path):
    """events.json -> [{"name", "dt" (aware UTC), "impact"}], vaxta görə sıralı."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except ValueError as e:
        raise NewsError("%s düzgün JSON deyil: %s" % (path, e))
    return parse_events(raw)


def parse_events(raw):
    if not isinstance(raw, list):
        raise NewsError("events siyahı olmalıdır")
    out = []
    for i, e in enumerate(raw):
        if not isinstance(e, dict) or not e.get("name"):
            raise NewsError("events[%d]: name lazımdır" % i)
        if e.get("impact", "high") not in IMPACT:
            raise NewsError("events[%d]: impact low/medium/high olmalıdır" % i)
        dt = parse_time(str(e.get("time", "")).replace(" ", "T") if e.get("time") else "")
        if dt is None:
            raise NewsError("events[%d] (%s): time 'YYYY-MM-DD HH:MM' (UTC) olmalıdır" % (i, e["name"]))
        out.append({"name": str(e["name"]), "dt": dt, "impact": e.get("impact", "high")})
    return sorted(out, key=lambda x: x["dt"])


def blackouts_from_events(events, before=30, after=30, min_impact="high"):
    """risk_gold cfg["blackouts_utc"] formatı: [("2026-12-10 13:00", "2026-12-10 14:00"), ...]."""
    f = "%Y-%m-%d %H:%M"
    return [((e["dt"] - datetime.timedelta(minutes=before)).strftime(f),
             (e["dt"] + datetime.timedelta(minutes=after)).strftime(f))
            for e in events if IMPACT[e["impact"]] >= IMPACT[min_impact]]


def upcoming(events, now, hours=24, min_impact="medium"):
    end = now + datetime.timedelta(hours=hours)
    return [e for e in events if now <= e["dt"] <= end and IMPACT[e["impact"]] >= IMPACT[min_impact]]


def news_flag(items, events, now, window_min=90, before=30, after=30):
    """Bal sistemi üçün xülasə. items etiketlənmiş olmalıdır (tag)."""
    since = now - datetime.timedelta(minutes=window_min)
    recent = [i for i in items if i["impact"] == "high" and i["time"] and since <= i["time"] <= now]
    nxt = next((e for e in events if e["dt"] >= now and IMPACT[e["impact"]] >= IMPACT["medium"]), None)
    in_black = any(IMPACT[e["impact"]] >= IMPACT["high"] and
                   e["dt"] - datetime.timedelta(minutes=before) <= now <= e["dt"] + datetime.timedelta(minutes=after)
                   for e in events)
    return {"high_impact_recent": len(recent), "tags": sorted({t for i in recent for t in i["tags"]}),
            "next_event": ({"name": nxt["name"], "impact": nxt["impact"],
                            "minutes": int((nxt["dt"] - now).total_seconds() // 60)} if nxt else None),
            "in_blackout": in_black, "caution": bool(recent) or in_black}


# ---------------------------------------------------------------- mesaj

def format_digest(items, events, now, max_items=8):
    L = ["📰 Qızıl xəbərləri (%s)" % fmt_time(now), ""]
    ups = upcoming(events, now)
    for e in ups:
        L.append("⏰ %s: %s (%s təsir)" % (fmt_time(e["dt"]), e["name"], e["impact"]))
    if ups:
        L.append("")
    if not items:
        L.append("Yeni xəbər yoxdur.")
    for it in items[:max_items]:
        L.append("%s %s  %s" % ("❗" if it["impact"] == "high" else "•", fmt_time(it["time"]) if it["time"] else "vaxt yoxdur",
                                it["title"]))
        L.append("   %s%s" % ("[" + ", ".join(it["tags"]) + "] " if it["tags"] else "", it["link"]))
    if len(items) > max_items:
        L.append("... və daha %d xəbər." % (len(items) - max_items))
    L += ["", NOTE]
    return "\n".join(L)


# ---------------------------------------------------------------- fayllar

def read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise NewsError("%s düzgün JSON deyil: %s" % (path, e))


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def check(feeds=None, events_path="events.json", state_path="state/news.json", now=None, hours=24,
          opener=None, min_impact="low", write_state=True):
    """Hamısı bir yerdə: oxu, etiketlə, yenisini seç, yadda saxla. Qaytarır (shown, events, flag, errors)."""
    now = now or utc_now()
    errors = []
    state = read_json(state_path, {})
    items = dedupe(tag(collect(feeds or DEFAULT_FEEDS, opener, errors)))
    shown = select(items, state, now, hours, min_impact=min_impact)
    events = load_events(events_path)
    flag = news_flag(items, events, now)
    if write_state:
        remember(items, state, now)
        write_json(state_path, state)
    return shown, events, flag, errors


if __name__ == "__main__":
    # Demo: sintetik RSS (real xəbər deyil)
    sample = b"""<?xml version="1.0"?><rss version="2.0"><channel>
      <item><title>Gold edges higher as Fed rate cut bets build</title><link>https://example.com/a</link>
      <guid>a1</guid><pubDate>Mon, 23 Nov 2026 08:40:00 GMT</pubDate><description>Dollar slips, Treasury yields fall.</description></item>
      <item><title>Silver steadies</title><link>https://example.com/b</link><guid>b1</guid>
      <pubDate>Mon, 23 Nov 2026 08:10:00 GMT</pubDate></item></channel></rss>"""
    now = datetime.datetime(2026, 11, 23, 9, 0, tzinfo=datetime.timezone.utc)
    items = dedupe(tag(parse_feed(sample, "DEMO")))
    ev = parse_events([{"name": "NÜMUNƏ hadisə", "time": "2026-11-23 13:30", "impact": "high"}])
    print(format_digest(select(items, {}, now), ev, now))
    print(news_flag(items, ev, now))
