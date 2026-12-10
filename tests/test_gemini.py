import json

import httpx2
import pytest
from google import genai

from models.settings import Settings, settings
from nodes.profile_builder import generate_and_save_profile
from utils.gemini import Generation, generate


def test_default_model_and_environment_override(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    args = {"gemini_api_key": "offline-key", "_env_file": None}
    assert Settings(**args).llm_model == "gemini-3.5-flash-lite"
    monkeypatch.setenv("LLM_MODEL", "gemini-4-hydrogen")
    assert Settings(**args).llm_model == "gemini-4-hydrogen"


def test_installed_sdk_sends_expected_request_and_parses_response(monkeypatch):
    requests = []

    def fake_google(request):
        requests.append(request)
        return httpx2.Response(200, json={
            "candidates": [{
                "content": {"parts": [{"text": '{"total": 1234.567890}'}], "role": "model"},
                "finishReason": "STOP",
            }],
            "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 10, "totalTokenCount": 30},
            "modelVersion": "gemini-3.5-flash-lite",
        })

    sdk_client = genai.Client

    def client_with_test_transport(**kwargs):
        transport = httpx2.MockTransport(fake_google)
        kwargs["http_options"].client_args = {"transport": transport}
        kwargs["http_options"].async_client_args = {"transport": transport}
        return sdk_client(**kwargs)

    monkeypatch.setattr(settings, "gemini_api_key", "offline-key")
    monkeypatch.setattr(settings, "llm_model", "gemini-3.5-flash-lite")
    monkeypatch.setattr(genai, "Client", client_with_test_transport)

    generation = generate("Synthetic invoice", system_instruction="Extract the total.", json_output=True)
    assert generation.json_object() == {"total": "1234.567890"}
    assert generation.tokens == 30
    assert generation.model == "gemini-3.5-flash-lite"
    request, = requests
    assert request.url.path.endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert request.headers["x-goog-api-key"] == "offline-key"
    payload = json.loads(request.content)
    assert payload["generationConfig"]["responseMimeType"] == "application/json"
    assert payload["systemInstruction"]["parts"][0]["text"] == "Extract the total."
    assert payload["contents"][0]["parts"][0]["text"] == "Synthetic invoice"


def test_json_fences_and_invalid_response_shape():
    assert Generation("```json\n{\"total\": 12.00}\n```", "demo", 0).json_object() == {"total": "12.00"}
    with pytest.raises(ValueError, match="JSON object"):
        Generation("[]", "demo", 0).json_object()


def test_vendor_profile_uses_plain_text_from_shared_client(monkeypatch):
    captured = []

    def fake_generate(prompt):
        assert "Synthetic vendor document" in prompt
        return Generation("Use the final total.", "offline-model", 4)

    monkeypatch.setattr("nodes.profile_builder.generate", fake_generate)
    monkeypatch.setattr("nodes.profile_builder.save_vendor_rules", lambda *args: captured.append(args))
    assert generate_and_save_profile("07ABCDE1234F1Z5", {}, "Synthetic vendor document") == "Use the final total."
    assert captured == [("07ABCDE1234F1Z5", "Use the final total.")]
