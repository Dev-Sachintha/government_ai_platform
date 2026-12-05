"""Regression tests for uploaded image decoding and vision payloads."""
import base64
import io

from PIL import Image

import llm


class _VisionResponse:
    status_code = 200
    text = ""

    @staticmethod
    def json():
        return {"choices": [{"message": {"content": "Readable image text"}}]}


def _png_bytes(mode="RGB"):
    image = Image.new(mode, (24, 16), (255, 0, 0, 128) if mode == "RGBA" else (255, 0, 0))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_png_upload_is_encoded_as_real_jpeg_for_openai_compatible_vision(monkeypatch):
    captured = {}

    def fake_post(cfg, path, payload, timeout):
        captured.update(payload)
        assert path == "/chat/completions"
        return _VisionResponse()

    monkeypatch.setattr(llm, "_post", fake_post)
    cfg = {
        "provider": "openai",
        "base_url": "https://example.invalid/v1",
        "api_key": "test-key",
        "model": "text-model",
    }

    result = llm.describe_image(cfg, _png_bytes(), "Read this", "vision-model")

    image_url = captured["messages"][0]["content"][1]["image_url"]["url"]
    encoded = image_url.split(",", 1)[1]
    decoded = base64.b64decode(encoded)
    assert image_url.startswith("data:image/jpeg;base64,")
    assert decoded[:2] == b"\\xff\\xd8"
    assert result == "Readable image text"


def test_transparent_png_is_normalized_and_invalid_image_is_reported():
    normalized = llm._normalize_image_for_vision(_png_bytes("RGBA"))
    assert normalized[:2] == b"\\xff\\xd8"

    try:
        llm._normalize_image_for_vision(b"not an image")
    except llm.LLMError as error:
        assert "could not be decoded" in str(error)
    else:
        raise AssertionError("Invalid image bytes must raise LLMError")


def test_text_only_gpt_oss_preference_selects_available_vision_model(monkeypatch):
    llm._working_vision.pop("https://example.invalid/v1", None)
    monkeypatch.setattr(
        llm,
        "list_models",
        lambda cfg: [
            "openai/gpt-oss-120b",
            "meta-llama/llama-4-scout-17b-16e-instruct",
        ],
    )
    cfg = {"provider": "openai", "base_url": "https://example.invalid/v1"}
    selected = llm.resolve_vision_model(cfg, "openai/gpt-oss-120b")
    assert selected == "meta-llama/llama-4-scout-17b-16e-instruct"


def test_vision_fallback_retries_rate_limited_model_and_remembers_success(monkeypatch):
    cfg = {
        "provider": "openai",
        "base_url": "https://example.invalid/v1",
        "api_key": "test-key",
        "model": "text-model",
    }
    llm._working_vision.pop(cfg["base_url"], None)
    monkeypatch.setattr(llm, "resolve_vision_model", lambda config, preferred: preferred)
    monkeypatch.setattr(
        llm, "vision_candidates",
        lambda config, exclude=(): [m for m in ["vision-primary", "vision-backup"] if m not in exclude],
    )
    attempts = []

    def fake_describe(config, image_bytes, prompt, model, timeout=600):
        attempts.append(model)
        if model == "vision-primary":
            raise llm.LLMError("rate limited", kind="rate_limit")
        return "Extracted equation: x + 2 = 5"

    monkeypatch.setattr(llm, "describe_image", fake_describe)
    result = llm.describe_image_with_fallback(cfg, _png_bytes(), "Read this", "vision-primary")
    assert attempts == ["vision-primary", "vision-backup"]
    assert result == "Extracted equation: x + 2 = 5"
    assert llm._working_vision[cfg["base_url"]] == "vision-backup"


def test_vision_fallback_does_not_retry_authentication_errors(monkeypatch):
    cfg = {
        "provider": "openai",
        "base_url": "https://example.invalid/v1",
        "api_key": "test-key",
        "model": "text-model",
    }
    attempts = []
    monkeypatch.setattr(llm, "resolve_vision_model", lambda config, preferred: preferred)
    monkeypatch.setattr(llm, "vision_candidates", lambda config, exclude=(): ["vision-backup"])

    def fake_describe(config, image_bytes, prompt, model, timeout=600):
        attempts.append(model)
        raise llm.LLMError("bad API key")

    monkeypatch.setattr(llm, "describe_image", fake_describe)
    try:
        llm.describe_image_with_fallback(cfg, _png_bytes(), "Read this", "vision-primary")
    except llm.LLMError as error:
        assert "bad API key" in str(error)
    else:
        raise AssertionError("Authentication errors must be returned immediately")
    assert attempts == ["vision-primary"]
