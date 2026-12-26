"""A chave do Gemini vai no cabeçalho `x-goog-api-key` e nunca na URL (urlopen simulado, sem rede)."""

from __future__ import annotations

import io
import json
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any, List

import pytest

from app.services.llm.gemini import GeminiLLMProvider
from app.services.transcribers.gemini import GeminiTranscriber

FAKE_KEY = "chave-ficticia-para-teste"
UPLOAD_URL = "https://generativelanguage.googleapis.com/upload/sessao-ficticia"
SRT = "1\n00:00:00,000 --> 00:00:02,000\nAna: Bom dia.\n"


class FakeResponse(io.BytesIO):
    def __init__(self, payload: Any = None, upload_url: str = "") -> None:
        super().__init__(json.dumps(payload or {}).encode("utf-8"))
        self.headers = Message()
        if upload_url:
            self.headers["x-goog-upload-url"] = upload_url


@pytest.fixture()
def sent(monkeypatch: pytest.MonkeyPatch) -> List[urllib.request.Request]:
    requests: List[urllib.request.Request] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> FakeResponse:
        requests.append(req)
        if req.full_url == UPLOAD_URL:
            return FakeResponse({"file": {"uri": "https://exemplo.invalid/f1", "name": "files/f1"}})
        if "/upload/v1beta/files" in req.full_url:
            return FakeResponse(upload_url=UPLOAD_URL)
        if ":generateContent" in req.full_url:
            return FakeResponse({"candidates": [{"content": {"parts": [{"text": SRT}]}}]})
        return FakeResponse({"state": "ACTIVE"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return requests


def assert_key_only_in_header(req: urllib.request.Request) -> None:
    assert FAKE_KEY not in req.full_url
    assert "key=" not in req.full_url
    # urllib normaliza o nome do cabeçalho com `str.capitalize()`
    assert req.get_header("X-goog-api-key") == FAKE_KEY


def test_llm_sends_key_in_header(sent: List[urllib.request.Request]) -> None:
    GeminiLLMProvider(api_key=FAKE_KEY)._generate_json("oi")

    assert len(sent) == 1
    assert_key_only_in_header(sent[0])


def test_transcriber_sends_key_in_header_for_small_file(
    sent: List[urllib.request.Request], tmp_path: Path
) -> None:
    audio = tmp_path / "curto.mp3"
    audio.write_bytes(b"audio")

    assert GeminiTranscriber(api_key=FAKE_KEY)._transcribe_single_file(audio, "prompt") == SRT.strip()

    assert len(sent) == 1
    assert_key_only_in_header(sent[0])


def test_transcriber_sends_key_in_header_through_files_api(
    sent: List[urllib.request.Request], tmp_path: Path
) -> None:
    audio = tmp_path / "longo.mp3"
    with open(audio, "wb") as fh:
        fh.truncate(16 * 1024 * 1024)  # acima de 15 MB usa a Files API

    assert GeminiTranscriber(api_key=FAKE_KEY)._transcribe_single_file(audio, "prompt") == SRT.strip()

    # início do upload, envio, estado, generateContent e exclusão
    assert [r.get_method() for r in sent] == ["POST", "POST", "GET", "POST", "DELETE"]
    upload = sent.pop(1)
    assert upload.full_url == UPLOAD_URL
    assert FAKE_KEY not in str(upload.header_items())
    for req in sent:
        assert_key_only_in_header(req)
