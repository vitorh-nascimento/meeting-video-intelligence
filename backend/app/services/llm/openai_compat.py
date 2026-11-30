"""
Provedores compatíveis com Chat Completions:
- OpenAI API
- Azure OpenAI
- Ollama (100% local, com suporte nativo a janela expandida num_ctx e Map-Reduce para vídeos > 1h/2h)
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, List

from app.schemas import ChatAnswerResponse
from app.services.llm.base import (
    BaseLLMProvider,
    build_qa_prompt,
)


class OpenAICompatLLMProvider(BaseLLMProvider):
    """Suporta OpenAI, Azure OpenAI e Ollama via API HTTP padrão (sem SDK obrigatório)."""

    def __init__(
        self,
        *,
        provider_name: str,
        endpoint_url: str,
        headers: Dict[str, str],
        model: str,
        use_json_mode: bool = True,
        ollama_native_chat_url: str = "",
        timeout_seconds: int = 240,
    ) -> None:
        self.provider_name = provider_name
        self.endpoint_url = endpoint_url
        self.headers = headers
        self.model = model
        self.use_json_mode = use_json_mode
        self.ollama_native_chat_url = ollama_native_chat_url
        self.timeout_seconds = timeout_seconds

        if provider_name == "ollama":
            # num_ctx=16384 tokens (~50k chars): blocos pequenos e Map-Reduce acima de ~20k chars
            self.single_pass_max_chars = 20_000
            self.map_chunk_chars = 16_000
            self.map_chunk_overlap = 600
        else:
            # gpt-4o / gpt-4o-mini: 128k tokens de contexto
            self.single_pass_max_chars = 300_000
            self.map_chunk_chars = 120_000

    def _complete_json(self, prompt: str) -> str:
        return self._call_chat(prompt)

    @classmethod
    def for_openai(
        cls, api_key: str, model: str = "gpt-4o-mini", base_url: str = "https://api.openai.com/v1"
    ) -> "OpenAICompatLLMProvider":
        if not api_key:
            raise ValueError("Chave OPENAI_API_KEY não configurada.")
        url = f"{base_url.rstrip('/')}/chat/completions"
        return cls(
            provider_name="openai",
            endpoint_url=url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            model=model or "gpt-4o-mini",
            use_json_mode=True,
        )

    @classmethod
    def for_azure_openai(
        cls,
        endpoint: str,
        api_key: str,
        deployment: str,
        api_version: str = "2024-10-21",
    ) -> "OpenAICompatLLMProvider":
        if not (endpoint and api_key and deployment):
            raise ValueError(
                "Configure AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_API_KEY e AZURE_OPENAI_DEPLOYMENT."
            )
        url = f"{endpoint.rstrip('/')}/openai/deployments/{deployment}/chat/completions?api-version={api_version}"
        return cls(
            provider_name="azure_openai",
            endpoint_url=url,
            headers={"api-key": api_key, "Content-Type": "application/json"},
            model=deployment,
            use_json_mode=True,
        )

    @classmethod
    def for_ollama(
        cls, base_url: str = "http://127.0.0.1:11434", model: str = "qwen2.5:7b"
    ) -> "OpenAICompatLLMProvider":
        root = base_url.rstrip("/")
        return cls(
            provider_name="ollama",
            endpoint_url=f"{root}/v1/chat/completions",
            ollama_native_chat_url=f"{root}/api/chat",
            headers={"Content-Type": "application/json"},
            model=model or "qwen2.5:7b",
            use_json_mode=True,
            timeout_seconds=600,
        )

    def _call_chat(self, prompt: str) -> str:
        # Para Ollama, usa /api/chat nativo para garantir num_ctx=16384 (evita truncar reuniões longas no default 4k)
        if self.provider_name == "ollama" and self.ollama_native_chat_url:
            native_payload: Dict[str, Any] = {
                "model": self.model,
                "stream": False,
                "format": "json",
                "options": {
                    "temperature": 0.2,
                    "num_ctx": 16384,
                },
                "messages": [
                    {
                        "role": "system",
                        "content": "Você responde sempre com um objeto JSON válido seguindo exatamente o schema solicitado, em Português do Brasil.",
                    },
                    {"role": "user", "content": prompt},
                ],
            }
            req = urllib.request.Request(
                self.ollama_native_chat_url,
                data=json.dumps(native_payload).encode("utf-8"),
                headers=self.headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return str(data["message"]["content"])
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:500]
                raise RuntimeError(f"Erro HTTP {exc.code} no Ollama ({self.model}): {detail}") from exc
            except urllib.error.URLError as exc:
                raise RuntimeError(
                    f"Não foi possível conectar ao Ollama em {self.ollama_native_chat_url}. "
                    f"Verifique se o serviço está rodando (`ollama serve`). Detalhe: {exc}"
                ) from exc

        payload: Dict[str, Any] = {
            "model": self.model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "system",
                    "content": "Você responde sempre com um objeto JSON válido seguindo exatamente o schema solicitado.",
                },
                {"role": "user", "content": prompt},
            ],
        }
        if self.use_json_mode:
            payload["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            self.endpoint_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=self.headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return str(data["choices"][0]["message"]["content"])
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"Erro HTTP {exc.code} no provedor {self.provider_name}: {detail}") from exc

    def answer_question(
        self,
        *,
        question: str,
        segments: List[Dict[str, Any]],
        summary_short: str,
    ) -> ChatAnswerResponse:
        # Ollama roda com num_ctx=16384 tokens (~50k chars); acima disso ele descarta o INÍCIO do prompt
        # (instruções e pergunta). Mantém o contexto da transcrição bem abaixo desse limite.
        max_context_chars = 36_000 if self.provider_name == "ollama" else 120_000
        prompt = build_qa_prompt(
            question=question,
            segments=segments,
            summary_short=summary_short,
            max_context_chars=max_context_chars,
        )
        raw_text = self._call_chat(prompt)
        return self._parse_qa_json(raw_text)
