"""Provedor LLM Google Gemini API com Structured JSON Output."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, List

from app.config import resolve_gemini_model
from app.schemas import ChatAnswerResponse
from app.services.llm.base import (
    BaseLLMProvider,
    build_qa_prompt,
)


def candidate_text(candidate: Dict[str, Any]) -> str:
    """Junta o texto da resposta, sem as partes de raciocínio do modelo."""
    parts = (candidate.get("content") or {}).get("parts") or []
    return "".join(str(part.get("text") or "") for part in parts if not part.get("thought"))


class GeminiLLMProvider(BaseLLMProvider):
    provider_name = "gemini"
    # O Gemini Flash tem janela de ~1M tokens; o limite aqui é guiado pela qualidade da extração
    # e pelo teto de saída (maxOutputTokens), não pela entrada.
    single_pass_max_chars = 400_000
    map_chunk_chars = 150_000

    def __init__(self, api_key: str, model: str = "") -> None:
        self.api_key = api_key
        self.model = resolve_gemini_model(model)

    def _generate_json(self, prompt: str) -> str:
        if not self.api_key:
            raise ValueError("Chave GEMINI_API_KEY não configurada.")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "maxOutputTokens": 16384,
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": self.api_key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates", [])
                if not candidates:
                    raise RuntimeError("Resposta vazia do Google Gemini.")
                return candidate_text(candidates[0])
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"Erro HTTP {exc.code} na Gemini API: {detail}") from exc

    def _complete_json(self, prompt: str) -> str:
        return self._generate_json(prompt)

    def answer_question(
        self,
        *,
        question: str,
        segments: List[Dict[str, Any]],
        summary_short: str,
    ) -> ChatAnswerResponse:
        prompt = build_qa_prompt(question=question, segments=segments, summary_short=summary_short)
        raw_text = self._generate_json(prompt)
        return self._parse_qa_json(raw_text)
