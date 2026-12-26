"""
Teste manual do Gemini com uma chave real: transcrição, arquivo acima de 15 MB e extração.

Lê a chave de GEMINI_API_KEY ou, se a variável não existir, pede sem mostrar na tela.
Usa só um áudio fictício, criado na hora pela voz do Windows e apagado no fim.
As chamadas vão para a API do Google e podem ter custo.

Uso: python scripts/testar_gemini.py
Sai com código 0 se tudo passou e 1 se algo falhou.
"""

from __future__ import annotations

import getpass
import io
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any, Callable, List, Set

API = "https://generativelanguage.googleapis.com"
FILES_API_MIN_BYTES = 15 * 1024 * 1024
SPEECH = (
    "Welcome to the fictional planning meeting. We decided to paint the lighthouse orange. "
    "Carla will buy twelve ladders before Friday. The next meeting is about penguins."
)
EXPECTED_WORDS = ("lighthouse", "ladders", "penguins")

CREATE_SPEECH = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
$english = $voice.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'en-*' }
if ($english) { $voice.SelectVoice(@($english)[0].VoiceInfo.Name) }
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(48000, 'Sixteen', 'Stereo')
$voice.SetOutputToWaveFile($env:MVI_TEST_WAV, $format)
$voice.Speak($env:MVI_TEST_TEXT)
$voice.Dispose()
"""


class Failure(Exception):
    """Motivo de uma etapa ter falhado, em texto para o usuário."""


class RecordedResponse(io.BytesIO):
    def __init__(self, body: bytes, headers: Any) -> None:
        super().__init__(body)
        self.headers = headers


class Recorder:
    """Repassa as chamadas do app para a rede e anota o que o teste precisa conferir."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.urls: List[str] = []
        self.models: Set[str] = set()
        self.uploaded: List[str] = []
        self.open = urllib.request.urlopen

    def __call__(self, request: urllib.request.Request, *args: Any, **kwargs: Any) -> RecordedResponse:
        if self.key in request.full_url:
            raise Failure("a chave apareceu no endereço da chamada")
        self.urls.append(request.full_url)
        with self.open(request, *args, **kwargs) as response:
            body, headers = response.read(), response.headers
        try:
            data = json.loads(body)
        except ValueError:
            data = {}
        if data.get("modelVersion"):
            self.models.add(data["modelVersion"])
        if "file" in data:
            self.uploaded.append(data["file"]["name"])
        return RecordedResponse(body, headers)


def read_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and sys.stdin.isatty():
        key = getpass.getpass("Cole a chave do Gemini e tecle Enter (ela não aparece na tela): ").strip()
    return key


def create_audio(folder: Path) -> tuple[Path, Path]:
    """Cria a fala curta e uma cópia repetida até passar do limite que leva à Files API."""
    small, large = folder / "curto.wav", folder / "grande.wav"
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", CREATE_SPEECH],
        env={**os.environ, "MVI_TEST_WAV": str(small), "MVI_TEST_TEXT": SPEECH},
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0 or not small.exists():
        raise Failure(f"o Windows não gerou o áudio de teste: {result.stderr.strip()[:200]}")
    with wave.open(str(small), "rb") as source:
        params, frames = source.getparams(), source.readframes(source.getnframes())
    with wave.open(str(large), "wb") as target:
        target.setparams(params)
        target.writeframes(frames * (FILES_API_MIN_BYTES // len(frames) + 1))
    return small, large


def check_words(text: str) -> None:
    missing = [word for word in EXPECTED_WORDS if word not in text.lower()]
    if missing:
        raise Failure(f"a transcrição não trouxe as palavras esperadas: {', '.join(missing)}")


def check_remote_file_deleted(recorder: Recorder, name: str) -> None:
    request = urllib.request.Request(f"{API}/v1beta/{name}", headers={"x-goog-api-key": recorder.key})
    try:
        recorder.open(request, timeout=30).close()
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):  # o Google responde assim para um arquivo que não existe mais
            return
        raise
    raise Failure("o áudio enviado continua no Google depois do teste (ele expira em 48 horas)")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    key = read_key()
    if not key:
        print("FALHOU: defina GEMINI_API_KEY ou rode num terminal para digitar a chave.")
        return 1

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
    from app.services.llm.gemini import GeminiLLMProvider
    from app.services.transcribers.gemini import GeminiTranscriber

    recorder = Recorder(key)
    urllib.request.urlopen = recorder  # type: ignore[assignment]
    transcriber, llm = GeminiTranscriber(key), GeminiLLMProvider(key)
    failed: List[str] = []

    def step(name: str, action: Callable[[], str]) -> None:
        print(f"{name}...", flush=True)
        try:
            detail = action()
        except Exception as exc:
            failed.append(name)
            print(f"  FALHOU: {(str(exc) or type(exc).__name__).replace(key, '[chave]')}")
        else:
            print(f"  PASSOU: {detail}")

    def small_file() -> str:
        text = transcriber.transcribe(small, language="en")["texto_completo"]
        check_words(text)
        return f"{len(text.split())} palavras"

    def large_file() -> str:
        text = transcriber.transcribe(large, language="en")["texto_completo"]
        if not recorder.uploaded:
            raise Failure("o arquivo não passou pela Files API")
        check_words(text)
        check_remote_file_deleted(recorder, recorder.uploaded[-1])
        size = large.stat().st_size / (1024 * 1024)
        return f"{size:.1f} MB enviados pela Files API e apagados do Google"

    def extraction() -> str:
        analysis = llm.analyze_transcript(
            transcript_text=SPEECH,
            title="Reunião fictícia",
            template="Reunião Corporativa",
            categories=["Geral / Outros"],
            glossary=[],
            language="pt-BR",
            duration_seconds=15,
            duration_formatted="00:00:15",
            word_count=len(SPEECH.split()),
            default_media_type="Reunião",
        )
        if not analysis.decisoes:
            raise Failure("nenhuma decisão foi extraída")
        if not any("carla" in item.responsavel.lower() for item in analysis.action_items):
            raise Failure("a tarefa da Carla não foi extraída")
        return f"{len(analysis.decisoes)} decisão(ões) e {len(analysis.action_items)} tarefa(s)"

    print("As chamadas usam a sua chave e podem ter custo. O áudio é fictício.")
    with tempfile.TemporaryDirectory(prefix="mvi_gemini_") as folder:
        try:
            small, large = create_audio(Path(folder))
        except Exception as exc:
            print(f"FALHOU: {str(exc).replace(key, '[chave]')}")
            return 1
        step("1/3 Transcrição de áudio curto", small_file)
        step("2/3 Transcrição de arquivo acima de 15 MB", large_file)
        step("3/3 Extração de decisões e tarefas", extraction)

    print(f"Modelo pedido: {llm.model}. Modelo que respondeu: {', '.join(sorted(recorder.models)) or 'nenhum'}.")
    if failed:
        print(f"RESULTADO: FALHOU ({len(failed)} de 3)")
        return 1
    print("RESULTADO: PASSOU")
    return 0


if __name__ == "__main__":
    sys.exit(main())
