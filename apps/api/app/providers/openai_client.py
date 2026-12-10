"""OpenAI-compatible adapter (chat with validated JSON output, image generation, text-to-speech).

Uses plain HTTPS so any OpenAI-compatible endpoint can be configured via base_url.
"""
from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.errors import AgentError
from app.providers.config import OpenAIConfig

T = TypeVar("T", bound=BaseModel)


@dataclass
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""

    @property
    def cost_usd(self) -> Decimal:
        s = get_settings()
        prices = s.llm_model_prices.get(self.model)
        p_in, p_out = (Decimal(prices[0]), Decimal(prices[1])) if prices else (s.llm_input_usd_per_1m, s.llm_output_usd_per_1m)
        return (Decimal(self.input_tokens) * p_in + Decimal(self.output_tokens) * p_out) / Decimal(1_000_000)

    def add(self, other: LLMUsage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.model = other.model or self.model


def _raise_for(resp: httpx.Response, what: str) -> None:
    if resp.status_code < 400:
        return
    body = resp.text[:500]
    if resp.status_code in (401, 403):
        raise AgentError("PROVIDER_AUTH_FAILED", f"{what}: provider rejected the credentials ({resp.status_code})")
    if resp.status_code == 429 and ("insufficient_quota" in body or "no credits" in body.lower() or "billing" in body.lower()):
        # Out of credit is not temporary: retrying only delays the error.
        raise AgentError("PROVIDER_NO_CREDIT", f"{what}: the provider account has no credit left. Add credit in the provider's billing settings.")
    if resp.status_code == 429 or resp.status_code >= 500:
        raise AgentError("PROVIDER_UNAVAILABLE", f"{what}: HTTP {resp.status_code} {body}", retryable=True)
    raise AgentError("PROVIDER_REQUEST_REJECTED", f"{what}: HTTP {resp.status_code} {body}")


class OpenAIClient:
    def __init__(self, cfg: OpenAIConfig, transport: httpx.BaseTransport | None = None):
        self.cfg = cfg
        self._http = httpx.Client(
            base_url=cfg.base_url,
            headers={"Authorization": f"Bearer {cfg.api_key}"},
            timeout=httpx.Timeout(get_settings().openai_timeout_seconds, connect=10),
            transport=transport,
        )

    def _post(self, path: str, payload: dict, what: str) -> httpx.Response:
        try:
            resp = self._http.post(path, json=payload)
        except httpx.HTTPError as exc:
            raise AgentError("PROVIDER_UNAVAILABLE", f"{what}: {exc}", retryable=True) from exc
        _raise_for(resp, what)
        return resp

    # -- chat -----------------------------------------------------------------
    def complete_json(
        self,
        system: str,
        user: str,
        schema: type[T],
        *,
        temperature: float = 0.6,
        developer: str | None = None,
        model: str | None = None,
    ) -> tuple[T, LLMUsage]:
        """Ask for a JSON object and validate it against `schema`. One repair round on invalid output.

        Prompt layers: `system` (who the model is), optional `developer` (rules, constraints, output format) and
        `user` (the actual request). The developer layer is sent with the `developer` role; if a provider rejects
        that role (some OpenAI-compatible endpoints do), the call is repeated once with it merged into `system`.
        """
        schema_note = (
            "\n\nRespond with a single JSON object that conforms to this JSON Schema. No prose.\n"
            + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        )
        if developer and self.cfg.developer_role and OpenAIClient._developer_role_ok:
            head = [{"role": "system", "content": system}, {"role": "developer", "content": developer + schema_note}]
        else:
            head = [{"role": "system", "content": system + ("\n\n" + developer if developer else "") + schema_note}]
        try:
            return self._complete(head + [{"role": "user", "content": user}], schema, temperature, model)
        except AgentError as exc:
            if developer and len(head) == 2 and exc.code == "PROVIDER_REQUEST_REJECTED" and "developer" in exc.message.lower():
                OpenAIClient._developer_role_ok = False  # remember for this process
                merged = [{"role": "system", "content": system + "\n\n" + developer + schema_note}]
                return self._complete(merged + [{"role": "user", "content": user}], schema, temperature, model)
            raise

    _developer_role_ok = True

    def _complete(self, messages: list[dict], schema: type[T], temperature: float, model: str | None) -> tuple[T, LLMUsage]:
        usage = LLMUsage(model=model or self.cfg.model)
        last_error = ""
        for _ in range(2):
            resp = self._post(
                "/chat/completions",
                {
                    "model": model or self.cfg.model,
                    "messages": messages,
                    "response_format": {"type": "json_object"},
                    "temperature": temperature,
                },
                "chat completion",
            )
            data = resp.json()
            u = data.get("usage") or {}
            usage.add(LLMUsage(int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0))))
            try:
                content = data["choices"][0]["message"]["content"] or ""
                return schema.model_validate_json(content), usage
            except (KeyError, IndexError, ValidationError, ValueError) as exc:
                last_error = str(exc)[:1500]
                messages = [*messages, {"role": "assistant", "content": str(data.get("choices", ""))[:3000]},
                            {"role": "user", "content": f"That output was invalid: {last_error}\nReturn corrected JSON only."}]
        raise AgentError("LLM_INVALID_OUTPUT", f"Model did not return valid structured output: {last_error}", retryable=True)

    # -- images -----------------------------------------------------------------
    def generate_image(self, prompt: str, aspect_ratio: str) -> bytes:
        size = {"16:9": "1536x1024", "9:16": "1024x1536"}.get(aspect_ratio, "1024x1024")
        resp = self._post(
            "/images/generations",
            {"model": self.cfg.image_model, "prompt": prompt, "size": size, "n": 1},
            "image generation",
        )
        item = (resp.json().get("data") or [{}])[0]
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        if item.get("url"):
            try:
                img = httpx.get(item["url"], timeout=60)
                img.raise_for_status()
                return img.content
            except httpx.HTTPError as exc:
                raise AgentError("PROVIDER_UNAVAILABLE", f"image download failed: {exc}", retryable=True) from exc
        raise AgentError("PROVIDER_EMPTY_RESPONSE", "Image provider returned no image data", retryable=True)

    # -- text to speech -----------------------------------------------------------
    def _speech_payload(self, text: str, voice: str | None, instructions: str | None) -> dict:
        payload = {"model": self.cfg.tts_model, "voice": voice or self.cfg.tts_voice, "input": text, "response_format": "mp3"}
        # Style instructions are only understood by the gpt-4o TTS family; older models reject unknown fields.
        if instructions and self.cfg.tts_model.startswith("gpt-4o"):
            payload["instructions"] = instructions
        return payload

    def synthesize_speech(self, text: str, *, voice: str | None = None, instructions: str | None = None) -> bytes:
        resp = self._post("/audio/speech", self._speech_payload(text, voice, instructions), "text-to-speech")
        if not resp.content:
            raise AgentError("PROVIDER_EMPTY_RESPONSE", "TTS provider returned no audio", retryable=True)
        return resp.content

    def stream_speech(self, text: str, *, voice: str | None = None, instructions: str | None = None) -> Iterator[bytes]:
        """Like synthesize_speech, but yields the MP3 as the provider makes it.

        The provider sends the first audio about 1 s after the request, while the whole clip takes about as long
        as it is to say, so playing it as it arrives lets the assistant start speaking several seconds sooner.
        Provider errors are raised here, before the first byte, so the caller can still answer with an error.
        """
        request = self._http.build_request("POST", "/audio/speech", json=self._speech_payload(text, voice, instructions))
        try:
            resp = self._http.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise AgentError("PROVIDER_UNAVAILABLE", f"text-to-speech: {exc}", retryable=True) from exc
        if resp.status_code >= 400:
            try:
                resp.read()
            finally:
                resp.close()
            _raise_for(resp, "text-to-speech")

        def chunks() -> Iterator[bytes]:
            try:
                yield from resp.iter_bytes()
            except httpx.HTTPError:
                return  # cut short mid-clip: the listener hears what arrived
            finally:
                resp.close()

        return chunks()

    def check(self) -> tuple[bool, str]:
        """Cheap credential check (listing models is free). Returns (ok, human-readable reason)."""
        try:
            resp = self._http.get("/models", timeout=8)
        except httpx.HTTPError as exc:
            return False, f"cannot reach {self.cfg.base_url} ({type(exc).__name__})"
        if resp.status_code == 200:
            return True, "API key accepted"
        if resp.status_code == 401:
            return False, "the provider rejected the API key (401): check that you copied the whole secret key"
        if resp.status_code == 403:
            return False, "the API key is not allowed to use this API (403): check the key's project and permissions"
        if resp.status_code == 429:
            return False, "rate limited or out of credit (429): check billing on the provider's site"
        return False, f"unexpected response HTTP {resp.status_code}"

    def ping(self) -> bool:
        try:
            return self._http.get("/models", timeout=8).status_code == 200
        except httpx.HTTPError:
            return False
