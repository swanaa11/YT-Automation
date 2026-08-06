"""
llm.py — provider-agnostic LLM calls, all on free tiers.

Providers (selected by env LLM_PROVIDER):
  gemini             → Google Gemini API free tier (~1,500 req/day on Flash)
  openrouter         → OpenRouter free models (:free suffix)
  ollama             → local Ollama server (100% free, no key)
  openai_compatible  → any OpenAI-compatible endpoint (LLM_BASE_URL + LLM_API_KEY)
  none               → disable LLM (modules fall back to template builders)

Design rules:
  * Every call goes through with_retry() with exponential backoff + jitter.
  * 429 / 5xx responses are treated as retryable (RateLimitedError).
  * JSON responses are extracted defensively (code fences, leading text, etc.).
  * LLM replies are cached on disk (data/cache/llm/<hash>.json) so a retry
    never burns quota twice for the same prompt.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re

from lib import (RateLimitedError, cache_dir, env, http_get_json, load_json,
                 save_json, with_retry)

log = logging.getLogger("llm")

DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "openrouter": "deepseek/deepseek-chat-v3-0324:free",
    "ollama": "llama3.1",
    "openai_compatible": "",
}


class LLMUnavailable(Exception):
    """Raised when no provider is configured — callers fall back to templates."""


def provider() -> str:
    return env("LLM_PROVIDER", "gemini").strip().lower() or "none"


def model_name() -> str:
    m = env("LLM_MODEL", "").strip()
    return m or DEFAULT_MODELS.get(provider(), "")


def is_configured() -> bool:
    p = provider()
    if p == "none":
        return False
    if p == "gemini":
        return bool(env("GEMINI_API_KEY"))
    if p == "openrouter":
        return bool(env("OPENROUTER_API_KEY"))
    if p == "ollama":
        return True
    if p == "openai_compatible":
        return bool(env("LLM_BASE_URL"))
    return False


def _post_json(url: str, headers: dict, params: dict | None, body: dict,
               timeout: int = 180) -> dict:
    import requests
    resp = requests.post(url, headers=headers, params=params, json=body, timeout=timeout)
    if resp.status_code == 429:
        raise RateLimitedError(f"429 from {url}: {resp.text[:300]}")
    if resp.status_code >= 500:
        raise RateLimitedError(f"{resp.status_code} from {url}: {resp.text[:300]}")
    resp.raise_for_status()
    return resp.json()


def _call_gemini(system: str, user: str, json_mode: bool, temperature: float,
                 max_tokens: int) -> str:
    key = env("GEMINI_API_KEY")
    model = model_name()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "contents": [{"role": "user", "parts": [{"text": system + "\n\n" + user}]}],
        "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
    }
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    data = _post_json(url, {"x-goog-api-key": key}, None, body)
    try:
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts)
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(f"unexpected Gemini response: {json.dumps(data)[:500]}")


def _call_openrouter(system: str, user: str, json_mode: bool, temperature: float,
                     max_tokens: int) -> str:
    key = env("OPENROUTER_API_KEY")
    body = {
        "model": model_name(),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    data = _post_json("https://openrouter.ai/api/v1/chat/completions",
                      {"Authorization": f"Bearer {key}"}, None, body)
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(f"unexpected OpenRouter response: {json.dumps(data)[:500]}")


def _call_ollama(system: str, user: str, json_mode: bool, temperature: float,
                 max_tokens: int) -> str:
    base = env("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    body = {
        "model": model_name(),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "options": {"temperature": temperature, "num_predict": max_tokens},
    }
    if json_mode:
        body["format"] = "json"
    data = _post_json(f"{base}/api/chat", {}, None, body, timeout=600)
    try:
        return data["message"]["content"]
    except (KeyError, TypeError):
        raise RuntimeError(f"unexpected Ollama response: {json.dumps(data)[:500]}")


def _call_openai_compatible(system: str, user: str, json_mode: bool, temperature: float,
                            max_tokens: int) -> str:
    base = env("LLM_BASE_URL").rstrip("/")
    key = env("LLM_API_KEY", "")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    body = {
        "model": model_name(),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    data = _post_json(f"{base}/chat/completions", headers, None, body)
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(f"unexpected response: {json.dumps(data)[:500]}")


def _call(system: str, user: str, json_mode: bool, temperature: float, max_tokens: int) -> str:
    p = provider()
    if p == "gemini":
        return _call_gemini(system, user, json_mode, temperature, max_tokens)
    if p == "openrouter":
        return _call_openrouter(system, user, json_mode, temperature, max_tokens)
    if p == "ollama":
        return _call_ollama(system, user, json_mode, temperature, max_tokens)
    if p == "openai_compatible":
        return _call_openai_compatible(system, user, json_mode, temperature, max_tokens)
    raise LLMUnavailable(f"no LLM provider configured (LLM_PROVIDER={p!r})")


def _cache_key(parts: list) -> str:
    h = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return str(cache_dir() / "llm" / f"{h}.json")


def chat(system: str, user: str, *, temperature: float = 0.7, max_tokens: int = 1500,
         use_cache: bool = True, attempts: int = 3) -> str:
    """Plain-text LLM call with retry + optional disk cache."""
    if not is_configured():
        raise LLMUnavailable("LLM not configured (see .env LLM_PROVIDER)")
    cache_path = _cache_key([provider(), model_name(), system, user, str(temperature)])
    if use_cache and (hit := load_json(cache_path)):
        return hit["text"]
    text = with_retry(lambda: _call(system, user, False, temperature, max_tokens),
                      attempts=attempts, label="llm")
    if use_cache:
        save_json(cache_path, {"text": text})
    return text


def extract_json(text: str):
    """Pull the first balanced JSON object/array out of an LLM reply."""
    if not text:
        raise ValueError("empty LLM reply")
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    if start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
    start = text.find("[")
    if start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "[":
                depth += 1
            elif text[i] == "]":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
    raise ValueError(f"could not extract JSON from LLM reply: {text[:500]}")


def chat_json(system: str, user: str, *, temperature: float = 0.6,
              max_tokens: int = 2000, use_cache: bool = True, attempts: int = 3):
    """LLM call that must return JSON (with robust extraction + repair)."""
    if not is_configured():
        raise LLMUnavailable("LLM not configured (see .env LLM_PROVIDER)")
    cache_path = _cache_key([provider(), model_name(), "json", system, user, str(temperature)])
    if use_cache and (hit := load_json(cache_path)):
        return hit["data"]
    text = with_retry(lambda: _call(system, user, True, temperature, max_tokens),
                      attempts=attempts, label="llm-json")
    try:
        data = extract_json(text)
    except ValueError:
        log.warning("LLM returned invalid JSON, requesting repair…")
        repaired = _call("You are a JSON repair bot. Fix the JSON below and reply "
                         "with only the corrected JSON.", f"Broken JSON:\n{text[:6000]}",
                         True, 0.1, 2000)
        data = extract_json(repaired)
    if use_cache:
        save_json(cache_path, {"data": data})
    return data


def niche_to_music_keywords(niche: str) -> str:
    mapping = {
        "gaming": "epic action gaming",
        "animals": "cute happy animals",
        "facts": "mysterious ambient",
        "motivation": "inspiring emotional",
        "movie": "cinematic epic",
        "travel": "upbeat adventure",
        "food": "fun upbeat cooking",
        "fitness": "energetic workout",
        "tech": "futuristic electronic",
        "default": "upbeat positive",
    }
    return mapping.get((niche or "default").lower(), mapping["default"])
