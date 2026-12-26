"""
Validação do destino das URLs importadas.

A checagem acontece em dois momentos:
- antes de criar o job, para responder logo ao usuário;
- em cada conexão aberta pelo yt-dlp, o que cobre redirecionamentos, endereços de mídia
  informados pela página e mudanças de DNS entre a checagem e a conexão.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import urllib.request
from typing import Any, Dict, List
from urllib.parse import urlsplit

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_YOUTUBE_WITHOUT_SCHEME = re.compile(r"^(?:[\w-]+\.)*(?:youtube\.com|youtu\.be)/", re.IGNORECASE)

# Protocolos que o yt-dlp baixa dentro do próprio processo, passando pelo handler protegido.
_NATIVE_PROTOCOLS = {
    "http",
    "https",
    "m3u8",
    "m3u8_native",
    "http_dash_segments",
    "http_dash_segments_generator",
    "f4m",
    "ism",
}


class UnsafeUrlError(ValueError):
    """URL recusada. Como `ValueError`, o yt-dlp a converte em erro de download e mantém a mensagem."""


def is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = ip.ipv4_mapped or ip.sixtofour
        if embedded is None and ip in _NAT64:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None:
            ip = embedded
    return ip.is_global and not ip.is_multicast


def _resolve_public(host: str, port: int) -> List[str]:
    """Resolve o host e recusa se qualquer endereço não for público. `OSError` se não resolver."""
    addresses = [str(info[4][0]) for info in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)]
    if not all(is_public_ip(address) for address in addresses):
        raise UnsafeUrlError("Endereço não permitido: a URL aponta para uma rede interna ou reservada.")
    return addresses


def ensure_public_url(url: str) -> str:
    """
    Aceita só http/https com destino público e devolve a URL normalizada.
    Um host que não resolve passa por aqui e falha depois, na conexão.
    """
    normalized = url.strip()
    if _YOUTUBE_WITHOUT_SCHEME.match(normalized):
        normalized = f"https://{normalized}"
    try:
        parts = urlsplit(normalized)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise UnsafeUrlError("URL inválida.") from exc
    if parts.scheme not in ("http", "https") or not host:
        raise UnsafeUrlError("URL inválida: use um endereço http:// ou https://.")
    try:
        _resolve_public(host, port or 443)
    except (OSError, UnicodeError):
        pass
    return normalized


def _connect_public(address: tuple[str, int], timeout: Any, source_address: Any) -> socket.socket:
    """Substitui `socket.create_connection`: conecta exatamente no IP que foi verificado."""
    host, port = address
    error: OSError = OSError(f"Nenhum endereço encontrado para {host}")
    for ip in _resolve_public(host, port):
        try:
            return socket.create_connection((ip, port), timeout, source_address)
        except OSError as exc:
            error = exc
    raise error


class _DestinationGuard(urllib.request.BaseHandler):
    """Confere cada requisição do opener, inclusive as geradas por redirecionamento."""

    handler_order = 50  # antes do ProxyHandler do yt-dlp (100)

    def http_request(self, req: urllib.request.Request) -> urllib.request.Request:
        ensure_public_url(req.full_url)
        return req

    https_request = http_request

    def ftp_open(self, req: urllib.request.Request) -> None:
        raise UnsafeUrlError("URL inválida: use um endereço http:// ou https://.")


def _guard_connections(do_open: Any) -> Any:
    def guarded(http_class: Any, req: urllib.request.Request, **kwargs: Any) -> Any:
        # Com proxy configurado pelo usuário, a conexão é com o proxy e não com o destino;
        # nesse caso vale a checagem do destino feita em `_DestinationGuard`.
        if req.has_proxy() or getattr(req, "_tunnel_host", None):
            return do_open(http_class, req, **kwargs)

        def connection(*args: Any, **conn_kwargs: Any) -> Any:
            conn = http_class(*args, **conn_kwargs)
            conn._create_connection = _connect_public
            return conn

        return do_open(connection, req, **kwargs)

    return guarded


def guarded_youtube_dl(options: Dict[str, Any]) -> Any:
    """`YoutubeDL` que só abre conexões verificadas. Importa o yt-dlp sob demanda (é opcional)."""
    import yt_dlp
    from yt_dlp.networking._urllib import UrllibRH
    from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
    from yt_dlp.utils import determine_protocol

    class GuardedUrllibRH(UrllibRH):
        _SUPPORTED_URL_SCHEMES = ("http", "https", "data")

        def _create_instance(self, **kwargs: Any) -> Any:
            opener = super()._create_instance(**kwargs)
            for handler in opener.handlers:
                if isinstance(handler, urllib.request.AbstractHTTPHandler):
                    handler.do_open = _guard_connections(handler.do_open)
            opener.add_handler(_DestinationGuard())
            return opener

    class GuardedYoutubeDL(yt_dlp.YoutubeDL):
        def build_request_director(self, handlers: Any, preferences: Any = None) -> Any:
            # Os outros handlers (requests, curl_cffi, websockets) abririam conexões sem checagem.
            return super().build_request_director([GuardedUrllibRH], preferences)

        def dl(self, name: str, info: Dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            protocol = determine_protocol(info)
            if not set(protocol.split("+")) <= _NATIVE_PROTOCOLS:
                raise UnsafeUrlError(f"Tipo de transmissão não suportado na importação: {protocol}.")
            # Durante o download, o ffmpeg faria as próprias conexões. Ele volta a ficar
            # disponível no pós-processamento, que só lê o arquivo já baixado.
            token = FFmpegPostProcessor._ffmpeg_location.set("ffmpeg-desativado-no-download")
            try:
                return super().dl(name, info, *args, **kwargs)
            finally:
                FFmpegPostProcessor._ffmpeg_location.reset(token)

    return GuardedYoutubeDL({**options, "hls_prefer_native": True})
