"""Modelo padrão do Gemini e leitura da resposta (sem rede)."""

from __future__ import annotations

import pytest

from app.config import DEFAULT_GEMINI_MODEL
from app.services.llm import get_llm_provider
from app.services.llm.gemini import candidate_text
from app.services.transcribers import get_transcriber


@pytest.mark.parametrize(
    ("saved", "used"),
    [
        ("", DEFAULT_GEMINI_MODEL),
        ("gemini-2.5-flash", DEFAULT_GEMINI_MODEL),
        ("models/gemini-2.5-flash", DEFAULT_GEMINI_MODEL),
        ("gemini-3.8-flash", "gemini-3.8-flash"),
    ],
)
def test_retired_model_saved_by_the_user_is_replaced(saved: str, used: str) -> None:
    settings = {
        "gemini_api_key": "chave-de-teste",
        "llm_provider": "gemini",
        "transcriber_provider": "gemini",
        "gemini_llm_model": saved,
        "gemini_transcription_model": saved,
    }

    assert get_llm_provider(settings).model == used
    assert get_transcriber(settings).model == used


def test_answer_ignores_thinking_and_joins_the_text() -> None:
    parts = [{"text": "pensando", "thought": True}, {"text": '{"a":'}, {"text": " 1}"}]

    assert candidate_text({"content": {"parts": parts}}) == '{"a": 1}'
    assert candidate_text({"finishReason": "MAX_TOKENS"}) == ""
