"""Shared transport for Gemini Developer API generation requests."""

import json
from dataclasses import dataclass

from google import genai
from google.genai import types

from models.settings import settings


@dataclass(frozen=True)
class Generation:
    text: str
    model: str
    tokens: int

    def json_object(self) -> dict:
        content = self.text
        if content.startswith("```") and content.endswith("```"):
            _, _, content = content.partition("\n")
            content = content[:-3].strip()
        # Preserve decimal values until Pydantic's invoice and PO models parse them.
        value = json.loads(content, parse_float=str)
        if not isinstance(value, dict):
            raise ValueError("Gemini response must be a JSON object")
        return value


def generate(
    prompt: str,
    *,
    system_instruction: str | None = None,
    json_output: bool = False,
    temperature: float | None = None,
    top_p: float | None = None,
) -> Generation:
    model = settings.llm_model
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        response_mime_type="application/json" if json_output else None,
        temperature=temperature,
        top_p=top_p,
    )
    with genai.Client(
        api_key=settings.gemini_api_key,
        vertexai=False,
        http_options=types.HttpOptions(timeout=settings.request_timeout * 1000),
    ) as client:
        response = client.models.generate_content(model=model, contents=prompt, config=config)
    text = (response.text or "").strip()
    if not text:
        raise ValueError("Gemini returned no text")
    usage = response.usage_metadata
    return Generation(text, response.model_version or model, (usage.total_token_count or 0) if usage else 0)
