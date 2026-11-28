"""llm.py - pulsuz Gemini API (Google AI Studio) ilə JSON cavab. Yalniz standart kitabxana.
Model adları dəyişə bilər: config.json-da "llm.models" siyahısı, ilk işləyən istifadə olunur.
Key: GEMINI_API_KEY (https://aistudio.google.com/apikey). Pulsuz limitlər dəyişə bilər, AI Studio-da yoxla.
"""
import json
import re
import time
import urllib.error
import urllib.request

URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"


class LLM:
    def __init__(self, key, models, gap=6.0, max_calls=14, opener=None, sleep=time.sleep):
        self.key, self.models, self.gap, self.max_calls = key, list(models), gap, max_calls
        self.calls, self.errors, self.mi = 0, [], 0
        self._open, self._sleep = opener or urllib.request.urlopen, sleep

    def _post(self, model, system, user):
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json",
                                     "maxOutputTokens": 1200}}
        req = urllib.request.Request(URL % model, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "x-goog-api-key": self.key})
        with self._open(req, timeout=60) as r:
            j = json.loads(r.read().decode("utf-8"))
        return j["candidates"][0]["content"]["parts"][0]["text"]

    @staticmethod
    def parse(text):
        t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I)
        try:
            v = json.loads(t)
        except ValueError:
            m = re.search(r"\{.*\}", t, re.S)
            if not m:
                return None
            try:
                v = json.loads(m.group(0))
            except ValueError:
                return None
        return v if isinstance(v, dict) else None

    def ask_json(self, system, user):
        """dict və ya None. Heç vaxt istisna atmır."""
        if self.calls >= self.max_calls:
            return None
        if self.calls:
            self._sleep(self.gap)
        self.calls += 1
        tried = 0
        while tried < len(self.models):
            model = self.models[self.mi % len(self.models)]
            try:
                out = self.parse(self._post(model, system, user))
                if out is not None:
                    return out
                self.errors.append("%s: cavab JSON deyil" % model)
            except urllib.error.HTTPError as e:
                self.errors.append("%s: HTTP %d" % (model, e.code))
                if e.code == 429:
                    self._sleep(15)
            except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError) as e:
                self.errors.append("%s: %s" % (model, str(e).replace(self.key, "***")[:120]))
            self.mi += 1
            tried += 1
        return None
