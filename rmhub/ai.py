"""Pluggable AI providers and flashcard generation.

Keys come only from environment variables:
  claude              ANTHROPIC_API_KEY   model: RMHUB_CLAUDE_MODEL (default claude-sonnet-5-5)
  grok                XAI_API_KEY         model: RMHUB_GROK_MODEL   (default grok-4.5)
  openai-compatible   any server that speaks that API, e.g. Ollama:
                      RMHUB_OAI_BASE_URL, RMHUB_OAI_MODEL, optional RMHUB_OAI_API_KEY
"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Protocol

import requests

from .deck import MAX_BACK, MAX_FRONT, Card, Deck, DeckError
from .text import MATHS, plain, repair

TIMEOUT = 600
MAX_TOKENS = 16000  # includes the model's thinking, so a low limit cuts answers short


class AIError(RuntimeError):
    pass


class Provider(Protocol):
    name: str

    def complete(self, system: str, prompt: str, max_tokens: int = MAX_TOKENS,
                 images: list[bytes] | None = None) -> str: ...


def _need(var: str) -> str:
    val = os.environ.get(var)
    if not val:
        raise AIError(f"set the {var} environment variable")
    return val


def _post(name: str, url: str, **kw) -> dict:
    try:
        r = requests.post(url, **kw)
    except requests.RequestException as e:
        raise AIError(f"could not reach {name} ({type(e).__name__})") from e
    if r.status_code != 200:
        raise AIError(f"{name} API {r.status_code}: {r.text[:300]}")
    return r.json()


def _check_finished(name: str, reason: str | None) -> None:
    if reason in ("max_tokens", "length"):
        raise AIError(f"{name}'s answer was too long and got cut off; ask for something shorter")
    if reason in ("refusal", "content_filter"):
        raise AIError(f"{name} declined this request")


def _claude_content(prompt: str, images: list[bytes] | None) -> list[dict]:
    return [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(i).decode()}}
            for i in images or []] + [{"type": "text", "text": prompt}]


class ClaudeAPI:
    name = "claude-api"
    url = "https://api.anthropic.com/v1/messages"

    def __init__(self, model: str | None = None):
        self.key = _need("ANTHROPIC_API_KEY")
        self.model = model or os.environ.get("RMHUB_CLAUDE_MODEL", "claude-sonnet-5-5")

    def complete(self, system: str, prompt: str, max_tokens: int = MAX_TOKENS,
                 images: list[bytes] | None = None) -> str:
        r = _post("Claude", self.url, timeout=TIMEOUT, headers={
            "x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json",
        }, json={"model": self.model, "max_tokens": max_tokens, "system": system,
                 "messages": [{"role": "user", "content": _claude_content(prompt, images)}]})
        _check_finished("Claude", r.get("stop_reason"))
        return "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")


class OpenAICompatible:
    """Grok (xAI) and any OpenAI-compatible endpoint."""

    def __init__(self, name: str, base_url: str, model: str, key: str | None):
        self.name, self.base_url, self.model, self.key = name, base_url.rstrip("/"), model, key

    def complete(self, system: str, prompt: str, max_tokens: int = MAX_TOKENS,
                 images: list[bytes] | None = None) -> str:
        headers = {"content-type": "application/json"}
        if self.key:
            headers["authorization"] = f"Bearer {self.key}"
        content = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(i).decode()}}
                   for i in images or []]
        content = content + [{"type": "text", "text": prompt}] if content else prompt
        r = _post(self.name, f"{self.base_url}/chat/completions", timeout=TIMEOUT, headers=headers, json={
            "model": self.model, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]})
        choice = r["choices"][0]
        _check_finished(self.name, choice.get("finish_reason"))
        return choice["message"]["content"] or ""


def get_provider(name: str) -> Provider:
    name = name.lower()
    if name in ("claude", "claude-api"):
        return ClaudeAPI()
    if name == "grok":
        return OpenAICompatible("grok", "https://api.x.ai/v1",
                                os.environ.get("RMHUB_GROK_MODEL", "grok-4.5"), _need("XAI_API_KEY"))
    if name == "openai-compatible":
        return OpenAICompatible("openai-compatible", _need("RMHUB_OAI_BASE_URL"), _need("RMHUB_OAI_MODEL"),
                                os.environ.get("RMHUB_OAI_API_KEY"))
    raise AIError(f"unknown provider {name!r}: use claude, grok or openai-compatible")


SYSTEM = (
    "You write excellent spaced-repetition flashcards. Each card tests ONE fact or idea. "
    "Fronts are clear questions; backs are short, correct answers (add one line of explanation only if it helps). "
    f"Front at most {MAX_FRONT // 2} characters, back at most {MAX_BACK // 2} characters. Plain text, no markdown. "
    + MATHS + " "
    'Reply with JSON only: {"cards": [{"front": "...", "back": "...", "tags": ["..."]}]}'
)


def extract_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise AIError("model reply contained no JSON object")
    text = text[start:end + 1]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        try:  # LaTeX with single backslashes, such as "\\sigma", is not valid JSON
            data = json.loads(re.sub(r'\\(\\|["/bfnrt]|u[0-9a-fA-F]{4})|\\', lambda m: m[0] if m[1] else "\\\\", text))
        except json.JSONDecodeError:
            raise AIError(f"model reply was not valid JSON: {e}") from e
    return repair(data)


def generate_deck(provider: Provider, name: str, material: str, n: int = 20) -> Deck:
    """Ask the model for n cards about the material; validate before returning.
    Nothing is written to disk here, so a failure cannot corrupt a deck."""
    prompt = f"Make {n} flashcards from the material below.\n\n<material>\n{material.strip()}\n</material>"
    data = extract_json(provider.complete(SYSTEM, prompt))
    return deck_from_cards(data.get("cards"), name, provider.name)


def deck_from_cards(raw: object, name: str, source: str) -> Deck:
    if not isinstance(raw, list) or not raw:
        raise AIError("model returned no cards")
    cards = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        front, back = str(item.get("front", "")).strip(), str(item.get("back", "")).strip()
        if not front or not back or len(plain(front)) > MAX_FRONT or len(plain(back)) > MAX_BACK:
            continue  # drop unusable cards rather than fail the whole deck
        tags = [str(t) for t in item.get("tags", []) if isinstance(t, (str, int))][:5]
        cards.append(Card(front=front, back=back, tags=tags))
    if not cards:
        raise AIError("no valid cards in model reply")
    deck = Deck(name=name, cards=cards, source=f"ai:{source}")
    try:
        deck.validate()
    except DeckError as e:
        raise AIError(str(e)) from e
    return deck
