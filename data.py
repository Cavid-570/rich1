"""data.py - pulsuz bazar datası (Twelve Data). Yalniz standart kitabxana.

Twelve Data pulsuz plan: gündə 800 sorğu, dəqiqədə 8. API key: https://twelvedata.com (qeydiyyat pulsuzdur).
Qaytarılan şamlar entry_gold formatındadır: {t (UTC unix, şamın AÇILIŞ vaxtı), o, h, l, c, v}.
Forex/metal datasında həcm yoxdur, v=0 qoyulur (entry_gold bunu normal qəbul edir).
"""
import datetime
import json
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.twelvedata.com/time_series"
SYMBOLS = {"XAUUSD": "XAU/USD", "XAGUSD": "XAG/USD"}
INTERVALS = {"M1": "1min", "M5": "5min", "M15": "15min", "M30": "30min", "H1": "1h", "H4": "4h", "D1": "1day"}


class DataError(Exception):
    pass


def parse(payload, key_hint=""):
    if payload.get("status") == "error" or "values" not in payload:
        msg = str(payload.get("message", "naməlum xəta")).replace(key_hint, "***") if key_hint else payload.get("message")
        raise DataError("Twelve Data: %s" % msg)
    out = []
    for v in payload["values"]:
        dt = datetime.datetime.strptime(v["datetime"][:19], "%Y-%m-%d %H:%M:%S" if len(v["datetime"]) > 10
                                        else "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
        out.append({"t": int(dt.timestamp()), "o": float(v["open"]), "h": float(v["high"]),
                    "l": float(v["low"]), "c": float(v["close"]), "v": int(float(v.get("volume") or 0))})
    out.sort(key=lambda b: b["t"])
    return out


def fetch_bars(symbol, tf, apikey, size=300, opener=None):
    if symbol not in SYMBOLS or tf not in INTERVALS:
        raise DataError("naməlum simvol/taymfreym: %s %s" % (symbol, tf))
    q = urllib.parse.urlencode({"symbol": SYMBOLS[symbol], "interval": INTERVALS[tf], "outputsize": size,
                                "timezone": "UTC", "apikey": apikey})
    try:
        with (opener or urllib.request.urlopen)(urllib.request.Request(API + "?" + q), timeout=30) as r:
            payload = json.loads(r.read().decode("utf-8"))
    except urllib.error.URLError as e:
        raise DataError("Twelve Data-ya qoşulmaq olmadı: %s" % str(e.reason).replace(apikey, "***"))
    except ValueError:
        raise DataError("Twelve Data cavabı JSON deyil")
    return parse(payload, apikey)
