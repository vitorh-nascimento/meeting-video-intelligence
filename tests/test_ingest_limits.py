"""Limites da importação: tamanho, tipo, destino das URLs e origem das requisições (sem rede)."""

from __future__ import annotations

import io
import socket
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest
from fastapi.testclient import TestClient
from yt_dlp.networking.exceptions import RequestError
from yt_dlp.utils import DownloadError

from app.db import Database
from app.main import app
from app.routers import documents as doc_router
from app.routers import ingest as ingest_router
from app.routers import settings as settings_router
from app.services import media
from app.services.media import canonical_video_url, download_audio_from_url, extract_youtube_video_id
from app.services.pipeline import IngestionPipeline
from app.services.url_guard import UnsafeUrlError, ensure_public_url, guarded_youtube_dl, is_public_ip

PUBLIC_IP = "93.184.216.34"
INTERNAL_IP = "10.0.0.5"
VTT = b"WEBVTT\n\n00:00:01.000 --> 00:00:05.000\n<v Ana>Aprovamos o escopo da POC.</v>\n"


class FakeNetwork:
    """DNS e conexões simulados. `addresses` guarda os IPs com que o código tentou se conectar."""

    def __init__(self) -> None:
        self.dns: Dict[str, List[List[str]]] = {}
        self.responses: List[bytes] = []
        self.addresses: List[str] = []

    def resolve(self, host: str, *answers: List[str]) -> None:
        """Cada resposta vale para uma consulta; a última se repete."""
        self.dns[host] = list(answers)

    def getaddrinfo(self, host: str, port: Any, *_: Any, **__: Any) -> List[Any]:
        answers = self.dns.get(host)
        if answers is None:
            try:
                socket.inet_aton(host)
            except OSError:
                raise socket.gaierror(f"host desconhecido: {host}") from None
            answers = [[host]]
        ips = answers.pop(0) if len(answers) > 1 else answers[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]

    def unguarded_connection(self, address: Any, *_: Any, **__: Any) -> None:
        raise AssertionError(f"conexão sem checagem: {address}")

    def create_connection(self, address: Any, *_: Any, **__: Any) -> "FakeSocket":
        self.addresses.append(address[0])
        return FakeSocket(self.responses.pop(0))


class FakeSocket:
    def __init__(self, response: bytes) -> None:
        self.response = response

    def makefile(self, *_: Any, **__: Any) -> io.BytesIO:
        return io.BytesIO(self.response)

    def sendall(self, _: bytes) -> None: ...
    def setsockopt(self, *_: Any) -> None: ...
    def close(self) -> None: ...


def http_response(status: str, *headers: str, body: bytes = b"") -> bytes:
    lines = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", "Connection: close", *headers]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


@pytest.fixture()
def network(monkeypatch: pytest.MonkeyPatch) -> FakeNetwork:
    fake = FakeNetwork()
    monkeypatch.setattr(socket, "getaddrinfo", fake.getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", fake.create_connection)
    # Se a proteção falhar, o teste falha aqui em vez de abrir uma conexão real.
    monkeypatch.setattr("yt_dlp.networking._urllib.create_connection", fake.unguarded_connection)
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    return fake


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    isolated_db = Database(tmp_path / "limits.db")
    isolated_db.update_settings({"llm_provider": "heuristic"})
    isolated_pipeline = IngestionPipeline(database=isolated_db)
    for router in (ingest_router, doc_router, settings_router):
        monkeypatch.setattr(router, "db", isolated_db)
    monkeypatch.setattr(ingest_router, "pipeline", isolated_pipeline)
    monkeypatch.setattr(doc_router, "pipeline", isolated_pipeline)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    yield TestClient(app)


def saved_uploads(tmp_path: Path) -> List[Path]:
    return list((tmp_path / "data").rglob("uploads/*"))


# --- Arquivo -----------------------------------------------------------------


def post_file(client: TestClient, name: str, content: bytes) -> Any:
    return client.post("/api/ingest/file", files={"file": (name, content, "application/octet-stream")})


def test_file_just_over_limit_is_refused(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_UPLOAD_MB", "1")

    assert post_file(client, "no_limite.txt", b"Ana: ok. ".ljust(1024 * 1024)).status_code == 200
    resp = post_file(client, "grande.txt", b"a" * (1024 * 1024 + 1))

    assert resp.status_code == 413
    assert "1 MB" in resp.json()["detail"]
    assert client.get("/api/jobs").json()[0]["source_ref"] == "no_limite.txt"
    assert saved_uploads(tmp_path) == []


@pytest.mark.parametrize("declare_length", [True, False])
def test_oversized_body_is_refused_before_the_route(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, declare_length: bool
) -> None:
    monkeypatch.setenv("MAX_UPLOAD_MB", "1")
    sent = 0

    def body() -> Iterator[bytes]:
        nonlocal sent
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.mp4"\r\n\r\n'
        for _ in range(8):
            sent += 1
            yield b"a" * (1024 * 1024)
        yield b"\r\n--x--\r\n"

    headers = {"Content-Type": "multipart/form-data; boundary=x"}
    if declare_length:
        headers["Content-Length"] = str(8 * 1024 * 1024)
    resp = client.post("/api/ingest/file", content=body(), headers=headers)

    assert resp.status_code == 413
    assert client.get("/api/jobs").json() == []


@pytest.mark.parametrize("name", ["programa.exe", "pagina.html", "sem_extensao", "video.mp4.bat"])
def test_unknown_extension_is_refused(client: TestClient, tmp_path: Path, name: str) -> None:
    resp = post_file(client, name, VTT)

    assert resp.status_code == 415
    assert client.get("/api/jobs").json() == []
    assert saved_uploads(tmp_path) == []


def test_accepted_extension_ignores_case(client: TestClient) -> None:
    resp = post_file(client, "REUNIAO.VTT", VTT)

    assert resp.status_code == 200
    assert client.get(f"/api/jobs/{resp.json()['id']}").json()["status"] == "completed"


# --- URL ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "public"),
    [
        (PUBLIC_IP, True),
        ("2606:2800:220:1::1", True),
        ("64:ff9b::5db8:d822", True),  # NAT64 de um IPv4 público
        ("127.0.0.1", False),
        (INTERNAL_IP, False),
        ("169.254.1.1", False),
        ("100.64.0.1", False),
        ("0.0.0.0", False),
        ("224.0.0.1", False),
        ("::1", False),
        ("fe80::1", False),
        ("fd00::1", False),
        ("::ffff:127.0.0.1", False),
        ("64:ff9b::a00:5", False),
    ],
)
def test_public_ip_classification(address: str, public: bool) -> None:
    assert is_public_ip(address) is public


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/hosts",
        "ftp://exemplo.com/a.mp3",
        "exemplo.com/video",
        "http://127.0.0.1:8185/a.mp3",
        "http://[::1]/a.mp3",
        "http://intranet.exemplo/a.mp3",
        "http://misto.exemplo/a.mp3",
        "http://intranet.exemplo/youtube.com?v=dQw4w9WgXcQ",
    ],
)
def test_url_route_refuses_internal_or_unsupported_urls(client: TestClient, network: FakeNetwork, url: str) -> None:
    network.resolve("::1", ["::1"])
    network.resolve("intranet.exemplo", [INTERNAL_IP])
    network.resolve("misto.exemplo", [PUBLIC_IP, INTERNAL_IP])

    resp = client.post("/api/ingest/url", json={"url": url})

    assert resp.status_code == 400
    assert isinstance(resp.json()["detail"], str)
    assert client.get("/api/jobs").json() == []


@pytest.mark.parametrize(
    "url",
    [
        "https://videos.exemplo/aula",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "youtu.be/dQw4w9WgXcQ",
        "www.youtube.com/@canal/videos",
        "dQw4w9WgXcQ",
    ],
)
def test_url_route_accepts_public_urls(
    client: TestClient, network: FakeNetwork, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    for host in ("videos.exemplo", "www.youtube.com"):
        network.resolve(host, [PUBLIC_IP])
    received: List[str] = []
    monkeypatch.setattr(ingest_router.pipeline, "process_url", lambda **kw: received.append(kw["url"]))

    assert client.post("/api/ingest/url", json={"url": url}).status_code == 200
    assert received == [url]


def test_youtube_is_recognized_by_host() -> None:
    assert extract_youtube_video_id("https://m.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_youtube_video_id("http://intranet.exemplo/youtube.com?v=dQw4w9WgXcQ") is None
    assert extract_youtube_video_id("https://notyoutube.com/watch?v=dQw4w9WgXcQ") is None
    assert canonical_video_url("youtu.be/dQw4w9WgXcQ?t=30") == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert canonical_video_url("https://vimeo.com/1") == "https://vimeo.com/1"


def test_unresolvable_host_is_left_for_the_connection(network: FakeNetwork) -> None:
    assert ensure_public_url(" https://naoexiste.exemplo/a ") == "https://naoexiste.exemplo/a"


def test_download_accepts_public_audio(network: FakeNetwork, tmp_path: Path) -> None:
    network.resolve("midia.exemplo", [PUBLIC_IP])
    audio = http_response("200 OK", "Content-Type: audio/mpeg", body=b"ID3" + b"a" * 2000)
    network.responses = [audio] * 4

    path, _ = download_audio_from_url("http://midia.exemplo/aula.mp3", tmp_path)

    assert path.read_bytes().startswith(b"ID3")
    assert set(network.addresses) == {PUBLIC_IP}


@pytest.mark.parametrize("target", ["http://intranet.exemplo/a.mp3", "http://127.0.0.1/a.mp3", "ftp://midia.exemplo/a"])
def test_download_refuses_redirect_to_internal_address(network: FakeNetwork, tmp_path: Path, target: str) -> None:
    network.resolve("midia.exemplo", [PUBLIC_IP])
    network.resolve("intranet.exemplo", [INTERNAL_IP])
    network.responses = [http_response("302 Found", f"Location: {target}")] * 3

    with pytest.raises(RequestError, match="não permitido|URL inválida"):
        download_audio_from_url("http://midia.exemplo/aula.mp3", tmp_path)

    assert network.addresses == [PUBLIC_IP]


def test_download_checks_the_address_used_by_the_connection(network: FakeNetwork, tmp_path: Path) -> None:
    # As duas checagens de URL recebem o IP público; a consulta da conexão recebe o interno.
    network.resolve("muda.exemplo", [PUBLIC_IP], [PUBLIC_IP], [INTERNAL_IP])

    with pytest.raises(RequestError, match="não permitido"):
        download_audio_from_url("http://muda.exemplo/aula.mp3", tmp_path)

    assert network.addresses == []


def test_download_stops_at_the_size_limit(
    network: FakeNetwork, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(media, "get_max_upload_bytes", lambda: 1024)
    network.resolve("midia.exemplo", [PUBLIC_IP])
    network.responses = [http_response("200 OK", "Content-Type: audio/mpeg", body=b"ID3" + b"a" * 5000)] * 4

    with pytest.raises(ValueError, match="excede o limite"):
        download_audio_from_url("http://midia.exemplo/aula.mp3", tmp_path)


@pytest.mark.parametrize("failures", [1, 4])
def test_download_starts_over_when_the_media_link_is_refused(
    network: FakeNetwork, tmp_path: Path, failures: int
) -> None:
    # O YouTube às vezes entrega um link de mídia que responde 403; uma nova consulta gera outro.
    network.resolve("midia.exemplo", [PUBLIC_IP])
    audio = http_response("200 OK", "Content-Type: audio/mpeg", body=b"ID3" + b"a" * 2000)
    network.responses = [audio, http_response("403 Forbidden")] * failures + [audio] * 2

    path, _ = download_audio_from_url("http://midia.exemplo/aula.mp3", tmp_path)

    assert path.read_bytes().startswith(b"ID3")
    assert network.responses == []


def test_download_gives_up_after_repeated_refusals(network: FakeNetwork, tmp_path: Path) -> None:
    network.resolve("midia.exemplo", [PUBLIC_IP])
    audio = http_response("200 OK", "Content-Type: audio/mpeg", body=b"ID3" + b"a" * 2000)
    network.responses = [audio, http_response("403 Forbidden")] * (media.DOWNLOAD_ATTEMPTS + 1)

    with pytest.raises(DownloadError, match="403"):
        download_audio_from_url("http://midia.exemplo/aula.mp3", tmp_path)

    assert len(network.responses) == 2


@pytest.mark.parametrize("protocol", ["rtmp", "rtmp_ffmpeg", "websocket_frag"])
def test_download_refuses_protocols_outside_the_guard(tmp_path: Path, protocol: str) -> None:
    with guarded_youtube_dl({"quiet": True}) as ydl, pytest.raises(UnsafeUrlError):
        ydl.dl(str(tmp_path / "a.mp4"), {"id": "a", "ext": "mp4", "url": "x://exemplo/a", "protocol": protocol})


def test_ffmpeg_is_not_used_to_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor

    started: List[Any] = []
    monkeypatch.setattr("yt_dlp.downloader.external.Popen", lambda *a, **_: started.append(a))
    # Simula um ffmpeg instalado
    monkeypatch.setitem(FFmpegPostProcessor._version_cache, "ffmpeg", "7.0")
    live = {"id": "a", "ext": "mp4", "url": "https://exemplo/a.m3u8", "protocol": "m3u8_native", "is_live": True}

    with guarded_youtube_dl({"quiet": True, "no_warnings": True}) as ydl, pytest.raises(DownloadError):
        ydl.dl(str(tmp_path / "a.mp4"), live)

    assert started == []
    assert FFmpegPostProcessor._ffmpeg_location.get() is None


# --- Origem ------------------------------------------------------------------


def post_text(client: TestClient, **headers: str) -> int:
    body = {"title": "Teste", "text": "Ana: decidimos aprovar o escopo da POC."}
    return client.post("/api/ingest/text", json=body, headers=headers).status_code


@pytest.mark.parametrize("origin", ["https://outro.exemplo", "null", "http://localhost:9999", ""])
def test_unknown_origin_cannot_change_data(client: TestClient, origin: str) -> None:
    assert post_text(client, Origin=origin) == 403
    assert client.put("/api/settings", json={"settings": {}}, headers={"Origin": origin}).status_code == 403
    assert client.delete("/api/documents/x", headers={"Origin": origin}).status_code == 403
    upload = client.post("/api/ingest/file", files={"file": ("a.vtt", VTT)}, headers={"Origin": origin})
    assert upload.status_code == 403
    assert client.get("/api/jobs").json() == []


def test_known_origins_and_non_browser_clients_keep_working(client: TestClient) -> None:
    assert post_text(client) == 200
    assert post_text(client, Origin="http://mvi.localhost:5185") == 200
    assert post_text(client, Origin="http://localhost:9000", Host="localhost:9000") == 200
    assert post_text(client, Origin="http://192.168.0.10:8185", Host="192.168.0.10:8185") == 200
    assert client.get("/api/jobs", headers={"Origin": "https://outro.exemplo"}).status_code == 200


def test_same_origin_by_common_name_requires_configuration(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers: Dict[str, str] = {"Origin": "http://atas.exemplo:8185", "Host": "atas.exemplo:8185"}
    assert post_text(client, **headers) == 403

    monkeypatch.setenv("CORS_ORIGINS", "http://atas.exemplo:8185")
    assert post_text(client, **headers) == 200
