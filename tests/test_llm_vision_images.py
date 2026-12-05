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


def test_image_unsupported_response_is_classified_for_model_fallback():
    class BadImageResponse:
        status_code = 400
        text = '{"error": {"message": "image_url is not supported by this model"}}'

    cfg = {
        "provider": "openai",
        "base_url": "https://example.invalid/v1",
        "api_key": "test-key",
        "model": "text-model",
    }
    try:
        llm._raise_for_status(cfg, BadImageResponse())
    except llm.LLMError as error:
        assert error.kind == "no_vision"
        assert "rejected image input" in str(error)
    else:
        raise AssertionError("Unsupported image input must be eligible for vision fallback")


def test_rate_limit_and_gateway_errors_are_marked_retryable():
    class RateLimitResponse:
        status_code = 429
        text = '{"error": "rate limit"}'

    class GatewayResponse:
        status_code = 503
        text = "temporarily unavailable"

    cfg = {"provider": "openai", "base_url": "https://example.invalid/v1", "model": "vision"}
    for response, expected in (
        (RateLimitResponse(), "rate_limit"),
        (GatewayResponse(), "temporary"),
    ):
        try:
            llm._raise_for_status(cfg, response)
        except llm.LLMError as error:
            assert error.kind == expected
        else:
            raise AssertionError("Expected a retryable vision API error")
