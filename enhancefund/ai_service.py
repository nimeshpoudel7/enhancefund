"""
Shared Claude client for every AI feature in EnhanceFund.

Rule used across the app: Python does the math and makes decisions,
the model only reads, labels, converts text to filters and writes explanations.

Configuration (.env):
    ANTHROPIC_API_KEY=sk-ant-...
    AI_MODEL=claude-haiku-5-5        (optional, default below)
"""
import json
import logging
import os
import re

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-haiku-5-5"


class AIServiceError(Exception):
    """The AI call failed or returned something unusable."""


class AINotConfigured(AIServiceError):
    """ANTHROPIC_API_KEY is missing, so AI features fall back to rules."""


_client = None


def get_model():
    return os.getenv("AI_MODEL", DEFAULT_MODEL)


def is_configured():
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def get_client():
    global _client
    if not is_configured():
        raise AINotConfigured("ANTHROPIC_API_KEY is not set")
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic(timeout=120.0, max_retries=2)
    return _client


# Long digit runs (account / card / routing numbers) never need to leave the server.
_LONG_NUMBER = re.compile(r"\b\d[\d\s-]{7,}\d\b")


def redact(text):
    """Mask account-number-like sequences, keeping the last 4 digits."""

    def _mask(match):
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) < 8:
            return match.group(0)
        return "****" + digits[-4:]

    return _LONG_NUMBER.sub(_mask, text or "")


def _call(system, content, max_tokens, output_format=None, effort="low"):
    import anthropic

    client = get_client()
    params = {
        "model": get_model(),
        "max_tokens": max_tokens,
        "system": system,
        "messages": content if isinstance(content, list) else [{"role": "user", "content": content}],
        "output_config": {"effort": effort},
    }
    if output_format is not None:
        params["output_config"]["format"] = output_format

    try:
        # Streaming avoids HTTP timeouts on long statement extractions.
        with client.messages.stream(**params) as stream:
            response = stream.get_final_message()
    except anthropic.AuthenticationError as exc:
        raise AIServiceError("Invalid ANTHROPIC_API_KEY") from exc
    except anthropic.RateLimitError as exc:
        raise AIServiceError("AI rate limit reached, please retry shortly") from exc
    except anthropic.APIStatusError as exc:
        raise AIServiceError(f"AI service error ({exc.status_code})") from exc
    except anthropic.APIConnectionError as exc:
        raise AIServiceError("Could not reach the AI service") from exc

    if response.stop_reason == "refusal":
        raise AIServiceError("The AI declined this request")
    if response.stop_reason == "max_tokens":
        raise AIServiceError("AI response was cut off (input too large)")

    text = "".join(block.text for block in response.content if block.type == "text").strip()
    if not text:
        raise AIServiceError("AI returned an empty response")
    return text


def ask_json(system, content, schema, max_tokens=4000, effort="low"):
    """Return a dict that matches `schema` (JSON-schema structured output)."""
    text = _call(
        system,
        content,
        max_tokens,
        output_format={"type": "json_schema", "schema": schema},
        effort=effort,
    )
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise AIServiceError("AI returned invalid JSON") from exc


def ask_text(system, content, max_tokens=800, effort="low"):
    """Return plain text from the model."""
    return _call(system, content, max_tokens, effort=effort)


def nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}
