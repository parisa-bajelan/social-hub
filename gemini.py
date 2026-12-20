"""Shared Google Gemini client for the whole app (stdlib only).

Key: `gemini_api_key` in app_settings.json (37_set_gemini_key.bat). Free tier, no billing.
- generate(...)        text or JSON answer, with model fallback and retries when Google is busy
- chat_tools(...)      one round of function calling (used by Pingo's chat)
- upload_file(path)    Gemini File API (videos/images up to 2 GB on the free tier), waits until ACTIVE
- file_part(...)       the part to put in a request for an uploaded file / a YouTube link

Models: app_settings `gemini_model` first, then gemini-flash-latest -> gemini-2.5-flash -> gemini-flash-lite-latest.
NOTE: on the free tier Google may use prompts/answers to improve its products - fine for our own page,
for paying clients' private data use a paid key or the local model.
"""
import json, mimetypes, os, re, time, urllib.error, urllib.request

import clients

BASE = "https://generativelanguage.googleapis.com"
DEFAULT_MODELS = ["gemini-flash-latest", "gemini-2.5-flash", "gemini-flash-lite-latest"]
BUSY = (500, 502, 503, 504)


class GeminiError(RuntimeError):
    pass


def key():
    return clients.settings().get("gemini_api_key") or ""


def available():
    return bool(key())


def models():
    m = clients.settings().get("gemini_model")
    return ([m] if m else []) + [x for x in DEFAULT_MODELS if x != m]


def _req(method, url, body=None, headers=None, timeout=300, raw=False):
    h = {"x-goog-api-key": key()}
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
    h.update(headers or {})
    r = urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=h), timeout=timeout)
    if raw:
        return r
    with r:
        return json.loads(r.read().decode("utf-8") or "{}")


def _err(e):
    raw = e.read().decode("utf-8", "replace")
    try:
        msg = json.loads(raw).get("error", {}).get("message", "") or raw[:300]
    except ValueError:
        msg = raw[:300]
    return e.code, msg


def friendly(code, msg):
    low = msg.lower()
    if "api key not valid" in low or "api_key_invalid" in low:
        return "The Gemini key is not valid - make a new one at aistudio.google.com/apikey and save it with 37_set_gemini_key.bat."
    if code == 429:
        return "Gemini's free limit is used up for now - try again in a few minutes (or tomorrow). " + msg[:160]
    if code in BUSY:
        return "Google's Gemini servers are busy right now - try again in a few minutes."
    if code == 403:
        return "Google refused (403): " + msg[:200]
    return "Gemini error %s: %s" % (code, msg[:250])


_BUSY_UNTIL = {}          # model -> time until which we skip it (it was overloaded)


def _call(body, timeout=300, model=None, quick=False, prefer=None):
    """POST generateContent with fallback across models + retries on busy servers. Returns (resp, model).
    quick=True (chat): one short retry per model, and models that were busy in the last 10 minutes go last."""
    if not available():
        raise GeminiError("No Gemini key yet - run 37_set_gemini_key.bat.")
    last = None
    order = [model] if model else models()
    if prefer and not model:
        order = [prefer] + [m for m in order if m != prefer]
    now = time.time()
    order = [m for m in order if _BUSY_UNTIL.get(m, 0) < now] + [m for m in order if _BUSY_UNTIL.get(m, 0) >= now]
    for m in order:
        for i, wait in enumerate((2, None) if quick else (4, 10, None)):
            try:
                resp = _req("POST", "%s/v1beta/models/%s:generateContent" % (BASE, m), body, timeout=timeout)
                _BUSY_UNTIL.pop(m, None)
                return resp, m
            except urllib.error.HTTPError as e:
                code, msg = _err(e)
                last = (code, msg)
                if code in BUSY and wait:
                    time.sleep(wait)
                    continue
                if code in BUSY:
                    _BUSY_UNTIL[m] = time.time() + 600
                    break                       # next model
                if code == 404 or ("not found" in msg.lower() and "model" in msg.lower()):
                    break                       # next model
                raise GeminiError(friendly(code, msg))
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise GeminiError("Couldn't reach Google (%s)." % e)
    raise GeminiError(friendly(*last) if last else "No Gemini model answered.")


def _text(resp):
    cand = (resp.get("candidates") or [{}])[0]
    return "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought")).strip()


def parse_json(text):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        return json.loads(t)
    except ValueError:
        for a, b in (("{", "}"), ("[", "]")):
            i, j = t.find(a), t.rfind(b)
            if i >= 0 and j > i:
                try:
                    return json.loads(t[i:j + 1])
                except ValueError:
                    pass
    return None


def generate(prompt, system=None, json_mode=False, parts=None, temperature=0.4, max_tokens=8192, timeout=300):
    """prompt: str. parts: extra parts (files, images) placed before the prompt.
    Returns text, or a parsed dict/list when json_mode=True."""
    body = {"contents": [{"role": "user", "parts": list(parts or []) + [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    resp, _ = _call(body, timeout)
    txt = _text(resp)
    if not json_mode:
        if not txt:
            raise GeminiError("Gemini returned an empty answer - try again.")
        return txt
    data = parse_json(txt)
    if data is None:
        raise GeminiError("Gemini's answer was not in the expected format - try again.")
    return data


# ---------------------------------------------------------------- function calling (Pingo)
def tools_from_openai(specs):
    """Convert OpenAI/Ollama-style tool specs to Gemini functionDeclarations."""
    out = []
    for s in specs:
        f = s.get("function", s)
        params = f.get("parameters") or {"type": "object", "properties": {}}
        decl = {"name": f["name"], "description": f.get("description", "")}
        if params.get("properties"):
            decl["parameters"] = params
        out.append(decl)
    return [{"functionDeclarations": out}]


def chat_round(contents, system, tools, temperature=0.3):
    """One request. Returns (text, calls, model_content, model) - calls = [{"name","args"}]."""
    body = {"contents": contents, "systemInstruction": {"parts": [{"text": system}]}, "tools": tools,
            "generationConfig": {"temperature": temperature, "maxOutputTokens": 2048}}
    fast = clients.settings().get("pingo_chat_model") or "gemini-flash-lite-latest"
    resp, model = _call(body, timeout=60, quick=True, prefer=fast)
    cand = (resp.get("candidates") or [{}])[0]
    content = cand.get("content") or {"role": "model", "parts": []}
    content["role"] = "model"
    calls = [{"name": p["functionCall"].get("name"), "args": p["functionCall"].get("args") or {}}
             for p in content.get("parts", []) if p.get("functionCall")]
    text = "".join(p.get("text", "") for p in content.get("parts", []) if p.get("text") and not p.get("thought")).strip()
    return text, calls, content, model


# ---------------------------------------------------------------- File API (videos / images)
def upload_file(path, mime=None, display_name=None, wait=True, timeout=300):
    """Upload a local file. Returns {"name","uri","mimeType","state"}."""
    if not available():
        raise GeminiError("No Gemini key yet - run 37_set_gemini_key.bat.")
    mime = mime or mimetypes.guess_type(path)[0] or "application/octet-stream"
    size = os.path.getsize(path)
    if size > 1900 * 1024 * 1024:
        raise GeminiError("The file is too big (max ~2 GB).")
    try:
        r = _req("POST", BASE + "/upload/v1beta/files", {"file": {"display_name": (display_name or os.path.basename(path))[:120]}},
                 headers={"X-Goog-Upload-Protocol": "resumable", "X-Goog-Upload-Command": "start",
                          "X-Goog-Upload-Header-Content-Length": str(size), "X-Goog-Upload-Header-Content-Type": mime},
                 timeout=60, raw=True)
        url = r.headers.get("X-Goog-Upload-URL") or r.headers.get("x-goog-upload-url")
        r.close()
        if not url:
            raise GeminiError("Google didn't give an upload address.")
        with open(path, "rb") as f:
            data = f.read()
        info = _req("POST", url, data, headers={"Content-Length": str(size), "X-Goog-Upload-Offset": "0",
                                                "X-Goog-Upload-Command": "upload, finalize"}, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise GeminiError(friendly(*_err(e)))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GeminiError("Upload to Google failed (%s)." % e)
    f = info.get("file") or {}
    t0 = time.time()
    while wait and f.get("state") == "PROCESSING" and time.time() - t0 < timeout:
        time.sleep(3)
        try:
            f = _req("GET", "%s/v1beta/%s" % (BASE, f["name"]), timeout=30)
        except urllib.error.HTTPError as e:
            raise GeminiError(friendly(*_err(e)))
    if f.get("state") == "FAILED":
        raise GeminiError("Google couldn't process this file (is it a normal video/image?).")
    if wait and f.get("state") not in (None, "ACTIVE"):
        raise GeminiError("Google is still processing the file - try again in a minute.")
    return f


def delete_file(name):
    try:
        _req("DELETE", "%s/v1beta/%s" % (BASE, name), timeout=30)
    except Exception:  # noqa - files expire after 48 h anyway
        pass


def file_part(f):
    return {"fileData": {"fileUri": f["uri"], "mimeType": f.get("mimeType", "video/mp4")}}


def youtube_part(video_id):
    return {"fileData": {"fileUri": "https://www.youtube.com/watch?v=" + video_id}}


def image_part_from_url(url, timeout=20):
    """Download a small image (thumbnail) and send it inline."""
    import base64
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "SocialHub/1.0"}), timeout=timeout) as r:
        data = r.read(8 * 1024 * 1024)
        mime = (r.headers.get("Content-Type") or "image/jpeg").split(";")[0]
    return {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}


def image_part_from_file(path):
    import base64
    with open(path, "rb") as f:
        return {"inlineData": {"mimeType": mimetypes.guess_type(path)[0] or "image/jpeg", "data": base64.b64encode(f.read()).decode()}}


if __name__ == "__main__":
    print(generate("Say hello from Pingo in 5 words."))


# ---------------------------------------------------------------- models list + text-to-speech (free tier)
_MODELS_CACHE = {"at": 0, "names": []}


def list_models():
    """Model ids this key can use (cached 6 h)."""
    if time.time() - _MODELS_CACHE["at"] < 6 * 3600 and _MODELS_CACHE["names"]:
        return _MODELS_CACHE["names"]
    names, token = [], ""
    for _ in range(5):
        try:
            r = _req("GET", "%s/v1beta/models?pageSize=200%s" % (BASE, ("&pageToken=" + token) if token else ""), timeout=30)
        except urllib.error.HTTPError as e:
            raise GeminiError(friendly(*_err(e)))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise GeminiError("Couldn't reach Google (%s)." % e)
        names += [m.get("name", "").split("/")[-1] for m in r.get("models", [])
                  if "generateContent" in (m.get("supportedGenerationMethods") or [])]
        token = r.get("nextPageToken")
        if not token:
            break
    _MODELS_CACHE.update(at=time.time(), names=names)
    return names


def _version(name):
    nums = re.findall(r"(\d+(?:\.\d+)?)", name)
    return float(nums[0]) if nums else 0.0


def tts_model():
    """Newest flash TTS model (free on the free tier); app_settings `gemini_tts_model` overrides."""
    m = clients.settings().get("gemini_tts_model")
    if m:
        return m
    tts = [n for n in list_models() if "tts" in n and "pro" not in n]
    if not tts:
        raise GeminiError("No text-to-speech model is available for this key.")
    tts.sort(key=lambda n: (_version(n), "lite" not in n, "preview" not in n), reverse=True)
    return tts[0]


VOICES = ["Kore", "Puck", "Charon", "Fenrir", "Aoede", "Zephyr", "Leda", "Orus"]


def tts(text, out_path, voice="Kore", style=""):
    """Text -> WAV file (24 kHz mono). style: e.g. 'energetic, curious, like a YouTube Shorts narrator'."""
    import base64, wave
    text = (text or "").strip()
    if not text:
        raise GeminiError("No text to read.")
    if len(text) > 4000:
        raise GeminiError("Text too long for one voiceover (max ~4000 characters).")
    model = tts_model()
    prompt = ("Say this %s:\n%s" % (style, text)) if style else text
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice if voice in VOICES else "Kore"}}}}}
    resp, _ = _call(body, timeout=180, model=model)
    parts = ((resp.get("candidates") or [{}])[0].get("content") or {}).get("parts", [])
    data = next((p["inlineData"] for p in parts if p.get("inlineData")), None)
    if not data:
        raise GeminiError("No audio came back - try again.")
    pcm = base64.b64decode(data.get("data", ""))
    rate = 24000
    m = re.search(r"rate=(\d+)", data.get("mimeType", ""))
    if m:
        rate = int(m.group(1))
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return {"path": out_path, "model": model, "seconds": round(len(pcm) / 2 / rate, 1)}
