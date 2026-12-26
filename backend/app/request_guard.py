"""Middlewares ASGI de entrada: tamanho máximo do corpo e origem das requisições que alteram dados."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_cors_origins, get_max_upload_bytes

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Folga para os campos e delimitadores do multipart; o limite exato do arquivo é conferido na rota.
MULTIPART_OVERHEAD_BYTES = 1024 * 1024


def upload_too_large_message() -> str:
    return f"O envio excede o limite de {get_max_upload_bytes() // (1024 * 1024)} MB (MAX_UPLOAD_MB)."


class BodySizeLimitMiddleware:
    """
    Interrompe a leitura do corpo ao passar do limite. Precisa ficar antes da rota porque o
    framework grava o multipart inteiro em arquivo temporário antes de chamá-la.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = get_max_upload_bytes() + MULTIPART_OVERHEAD_BYTES
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            response = JSONResponse({"detail": upload_too_large_message()}, status_code=413)
            await response(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(status_code=413, detail=upload_too_large_message())
            return message

        await self.app(scope, limited_receive, send)


def _is_local_or_ip(hostname: str) -> bool:
    if hostname == "localhost" or hostname.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return False


def is_allowed_origin(origin: str, host: str) -> bool:
    allowed = get_cors_origins()
    if origin in allowed or "*" in allowed:
        return True
    # Mesma origem em outra porta ou IP. Não vale para nomes comuns, cujo DNS pode ser
    # trocado para apontar ao servidor local: esses precisam estar em CORS_ORIGINS.
    try:
        parts = urlsplit(origin)
        return bool(parts.hostname) and parts.netloc == host and _is_local_or_ip(parts.hostname)
    except ValueError:
        return False


class OriginCheckMiddleware:
    """
    Recusa requisições que alteram dados vindas de outras páginas. O CORS só impede a leitura
    da resposta. Clientes sem navegador não enviam `Origin` e continuam funcionando.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in SAFE_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and not is_allowed_origin(origin, headers.get("host", "")):
                response = JSONResponse(
                    {"detail": "Origem não permitida. Inclua o endereço em CORS_ORIGINS."},
                    status_code=403,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
