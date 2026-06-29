"""
llm_caller.py
─────────────
Robust OpenRouter caller.
  • Retries on rate-limit / 5xx
  • Falls back to a secondary model if primary fails
  • Handles streaming or non-streaming
  • Parses tool_calls from any schema variation
"""

import json
import time
import requests
from typing import Optional

# ─────────────────────────────────────────────
# DEFAULTS  (caller can override at runtime)
# ─────────────────────────────────────────────
DEFAULT_PRIMARY_MODEL   = "meta-llama/llama-3.3-70b-instruct"   # fast, tool-capable
DEFAULT_FALLBACK_MODEL  = "google/gemini-2.0-flash-001"          # reliable fallback
OPENROUTER_URL          = "https://openrouter.ai/api/v1/chat/completions"
MAX_RETRIES             = 3
RETRY_DELAY_S           = 2


class LLMCaller:

    def __init__(self,
                 api_key: str,
                 primary_model:  str = DEFAULT_PRIMARY_MODEL,
                 fallback_model: str = DEFAULT_FALLBACK_MODEL,
                 site_url: str  = "http://localhost",
                 site_name: str = "AIAgent"):

        self.api_key        = api_key
        self.primary_model  = primary_model
        self.fallback_model = fallback_model
        self.site_url       = site_url
        self.site_name      = site_name

    def call(self, messages: list, tools: list,
             model: Optional[str] = None) -> dict:
        """
        Call OpenRouter.  Returns the parsed JSON response dict.
        Retries on transient errors; tries fallback model on hard failure.
        """
        chosen = model or self.primary_model

        for attempt in range(MAX_RETRIES):
            result = self._raw_call(messages, tools, chosen)

            # success
            if "choices" in result:
                return result

            error = result.get("error", {})
            code  = error.get("code") if isinstance(error, dict) else 0
            msg   = error.get("message","") if isinstance(error, dict) else str(error)

            # rate limit → wait and retry
            if code == 429 or "rate limit" in msg.lower():
                wait = RETRY_DELAY_S * (attempt + 1)
                print(f"[LLM] Rate limited. Waiting {wait}s …")
                time.sleep(wait)
                continue

            # bad model → switch to fallback
            if code in (400, 404) or "model" in msg.lower():
                if chosen != self.fallback_model:
                    print(f"[LLM] Model '{chosen}' failed ({msg}). Trying fallback …")
                    chosen = self.fallback_model
                    continue

            # other error
            print(f"[LLM] Error (attempt {attempt+1}): {json.dumps(error)}")
            time.sleep(RETRY_DELAY_S)

        # last-ditch attempt with fallback
        if chosen != self.fallback_model:
            print(f"[LLM] All retries failed. Trying fallback model …")
            return self._raw_call(messages, tools, self.fallback_model)

        return {"error": "LLM call failed after all retries.", "choices": []}

    def _raw_call(self, messages: list, tools: list, model: str) -> dict:
        payload = {
            "model":       model,
            "messages":    messages,
            "tool_choice": "auto",
        }
        if tools:
            payload["tools"] = tools

        try:
            resp = requests.post(
                OPENROUTER_URL,
                headers={
                    "Authorization":  f"Bearer {self.api_key}",
                    "Content-Type":   "application/json",
                    "HTTP-Referer":   self.site_url,
                    "X-Title":        self.site_name,
                },
                json    = payload,
                timeout = 60
            )
            data = resp.json()
            return data
        except requests.exceptions.Timeout:
            return {"error": {"code": 408, "message": "Request timed out"}}
        except requests.exceptions.ConnectionError as e:
            return {"error": {"code": 503, "message": str(e)}}
        except Exception as e:
            return {"error": {"code": 500, "message": str(e)}}

    # ────────────────────────────────────────
    # RESPONSE PARSING  (tolerant)
    # ────────────────────────────────────────
    @staticmethod
    def extract_reply(data: dict) -> tuple[str, list]:
        """
        Returns (text_reply, tool_calls_list).
        Handles OpenRouter's various response shapes.
        """
        if not data.get("choices"):
            return "", []

        choice  = data["choices"][0]
        message = choice.get("message") or {}

        content    = message.get("content") or ""
        tool_calls = message.get("tool_calls") or []

        # parse tool call arguments safely
        parsed_tcs = []
        for tc in tool_calls:
            fn   = tc.get("function", {})
            name = fn.get("name","")
            raw  = fn.get("arguments","")

            if isinstance(raw, dict):
                args = raw
            else:
                try:
                    args = json.loads(raw)
                except json.JSONDecodeError:
                    # try to extract JSON from dirty string
                    m = __import__("re").search(r"\{.*\}", raw, __import__("re").DOTALL)
                    args = json.loads(m.group()) if m else {}

            parsed_tcs.append({
                "id":   tc.get("id","tc_0"),
                "name": name,
                "args": args
            })

        return content, parsed_tcs
