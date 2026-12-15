"""Protocolo de comunicação do SDFS.

Cada mensagem trafega sobre TCP como um *frame*:

    +----------------+-------------------------+---------------------+
    | 4 bytes (uint32| cabeçalho JSON (UTF-8)  | payload binário     |
    | big-endian) =  | com o campo             | (opcional, tamanho  |
    | tamanho do JSON| "payload_len"           |  = payload_len)     |
    +----------------+-------------------------+---------------------+

O cabeçalho JSON carrega a operação (``op``) ou o tipo da mensagem
(``type``) e seus parâmetros. O payload carrega os bytes de um bloco do
arquivo durante upload/download.
"""

from __future__ import annotations

import json
import socket
import struct
from typing import Any

PROTOCOL_VERSION = 1

#: Tamanho padrão de bloco de transferência (64 KiB).
DEFAULT_CHUNK_SIZE = 64 * 1024
#: Maior bloco aceito em um único frame (8 MiB).
MAX_CHUNK_SIZE = 8 * 1024 * 1024
#: Maior cabeçalho JSON aceito (1 MiB) — protege contra frames malformados.
MAX_HEADER_SIZE = 1024 * 1024

_LEN = struct.Struct("!I")


class ProtocolError(Exception):
    """Frame inválido ou fora do formato esperado."""


class ConnectionClosed(ProtocolError):
    """A conexão foi encerrada pelo outro lado (possivelmente no meio de um frame)."""


def encode_frame(header: dict[str, Any], payload: bytes = b"") -> bytes:
    """Serializa um cabeçalho + payload em um frame pronto para envio."""
    h = dict(header)
    h["payload_len"] = len(payload)
    data = json.dumps(h, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_HEADER_SIZE:
        raise ProtocolError("cabeçalho grande demais")
    return _LEN.pack(len(data)) + data + payload


def send_msg(sock: socket.socket, header: dict[str, Any], payload: bytes = b"") -> None:
    """Envia uma mensagem completa pelo socket."""
    sock.sendall(encode_frame(header, payload))


def recv_exact(sock: socket.socket, n: int) -> bytes:
    """Lê exatamente ``n`` bytes do socket ou lança :class:`ConnectionClosed`."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(n - len(buf), 1024 * 1024))
        if not chunk:
            raise ConnectionClosed(f"conexão encerrada após {len(buf)} de {n} bytes")
        buf += chunk
    return bytes(buf)


def recv_msg(sock: socket.socket) -> tuple[dict[str, Any], bytes]:
    """Recebe uma mensagem e retorna ``(cabeçalho, payload)``."""
    (hlen,) = _LEN.unpack(recv_exact(sock, _LEN.size))
    if hlen > MAX_HEADER_SIZE:
        raise ProtocolError(f"cabeçalho de {hlen} bytes excede o limite")
    try:
        header = json.loads(recv_exact(sock, hlen).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"cabeçalho JSON inválido: {exc}") from exc
    if not isinstance(header, dict):
        raise ProtocolError("cabeçalho deve ser um objeto JSON")
    plen = header.pop("payload_len", 0)
    if not isinstance(plen, int) or plen < 0 or plen > MAX_CHUNK_SIZE:
        raise ProtocolError(f"payload_len inválido: {plen!r}")
    payload = recv_exact(sock, plen) if plen else b""
    return header, payload
