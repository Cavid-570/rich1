"""market_data.py - pulsuz əlavə data: Yahoo Finance (həcmli fyuçers, DXY, US10Y) və FRED (fundamental).
Yalniz standart kitabxana. Bütün funksiyalar xəta verəndə DataError atır; çağıran bot davam edir.
Yahoo rəsmi API deyil: bəzən bloklayır. Buna görə bütün istifadəsi 'opsional'dır.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (compatible; gold-signal-bot/2.0)"
YSYM = {"XAUUSD": "GC=F", "XAGUSD": "SI=F", "DXY": "DX-Y.NYB", "US10Y": "^TNX"}
YURL = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=%s&range=%s"
FRED = "https://api.stlouisfed.org/fred/series/observations"


class MDError(Exception):
    pass


def _get(url, opener=None, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            return json.loads(r.read(3000000).decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise MDError("HTTP %d: %s" % (e.code, url.split("?")[0]))
    except urllib.error.URLError as e:
        raise MDError("qoşulmaq olmadı: %s" % e.reason)
    except (ValueError, OSError) as e:
        raise MDError("cavab oxunmadı: %s" % e)


def parse_yahoo(payload):
    ch = payload.get("chart", {})
    if ch.get("error") or not ch.get("result"):
        raise MDError("Yahoo: %s" % (ch.get("error") or "boş cavab"))
    res = ch["result"][0]
    ts = res.get("timestamp") or []
    q = res["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(ts):
        try:
            o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
            v = q["volume"][i]
        except (KeyError, IndexError):
            continue
        if None in (o, h, l, c):
            continue
        out.append({"t": int(t), "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": int(v or 0)})
    out.sort(key=lambda b: b["t"])
    return out


def yahoo_bars(name, interval, rng, opener=None):
    sym = YSYM.get(name, name)
    return parse_yahoo(_get(YURL % (urllib.parse.quote(sym, safe=""), interval, rng), opener))


def fred_series(series_id, key, n=40, opener=None):
    """[(tarix, dəyər)] köhnədən yeniyə. Boş ('.') dəyərlər atılır."""
    q = urllib.parse.urlencode({"series_id": series_id, "api_key": key, "file_type": "json",
                                "sort_order": "desc", "limit": n})
    try:
        j = _get(FRED + "?" + q, opener)
    except MDError as e:
        raise MDError(str(e).replace(key, "***"))
    out = []
    for o in j.get("observations", []):
        try:
            out.append((o["date"], float(o["value"])))
        except (ValueError, KeyError):
            continue
    return list(reversed(out))


def fundamentals(fred_key, opener=None):
    """10 illik real gəlir (DFII10), Fed faizi (DFF), ABŞ CPI illik %. Hər biri ayrıca uğursuz ola bilər."""
    out = {"source": "FRED"}
    try:
        ry = fred_series("DFII10", fred_key, 40, opener)
        if len(ry) >= 2:
            back = ry[-21] if len(ry) >= 21 else ry[0]
            out["real_yield_10y"] = {"last": ry[-1][1], "date": ry[-1][0], "chg_20d": round(ry[-1][1] - back[1], 3)}
    except MDError as e:
        out["real_yield_err"] = str(e)
    try:
        ff = fred_series("DFF", fred_key, 5, opener)
        if ff:
            out["fed_funds"] = {"last": ff[-1][1], "date": ff[-1][0]}
    except MDError as e:
        out["fed_funds_err"] = str(e)
    try:
        cpi = fred_series("CPIAUCSL", fred_key, 15, opener)
        if len(cpi) >= 13:
            out["cpi_yoy_pct"] = {"last": round(100.0 * (cpi[-1][1] / cpi[-13][1] - 1), 2), "date": cpi[-1][0]}
    except MDError as e:
        out["cpi_err"] = str(e)
    return out
