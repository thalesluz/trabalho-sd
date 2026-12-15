"""Servidor de armazenamento SDFS.

Cada conexão TCP é atendida por uma thread (``ThreadingTCPServer``). Uma
conexão pode executar várias operações em sequência.

Operações (campo ``op`` do cabeçalho):

``HELLO``     handshake; retorna versão do protocolo
``LIST``      lista arquivos (caminho, tamanho, SHA-256, versão) e a revisão
``STAT``      metadados de um arquivo
``UPLOAD``    inicia/retoma upload; seguido de mensagens ``CHUNK`` e ``COMMIT``
``DOWNLOAD``  envia o arquivo em blocos a partir de ``offset``
``DELETE``    remove um arquivo
"""

from __future__ import annotations

import logging
import socket
import socketserver
import threading
from typing import Any

from . import protocol
from .errors import SDFSError
from .hashing import sha256_bytes
from .protocol import ConnectionClosed, ProtocolError, recv_msg, send_msg
from .storage import ANY, Storage

log = logging.getLogger("sdfs.server")


class ServerFaults:
    """Injeção de falhas no servidor, para demonstração e testes.

    ``corrupt_download_chunks``: índices de blocos que serão corrompidos
    (uma única vez cada) no próximo download — simula ruído na rede.
    """

    def __init__(self, corrupt_download_chunks: set[int] | None = None):
        self.corrupt_download_chunks = set(corrupt_download_chunks or ())
        self._lock = threading.Lock()

    def take_corruption(self, index: int) -> bool:
        with self._lock:
            if index in self.corrupt_download_chunks:
                self.corrupt_download_chunks.discard(index)
                return True
            return False


class _Handler(socketserver.BaseRequestHandler):
    server: "_TCPServer"

    def setup(self) -> None:
        self.peer = "%s:%s" % self.client_address[:2]
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.request.settimeout(self.server.owner.idle_timeout)
        log.info("[%s] conectado", self.peer)

    def handle(self) -> None:
        sock: socket.socket = self.request
        while True:
            try:
                header, _ = recv_msg(sock)
            except ConnectionClosed:
                break
            except (ProtocolError, OSError) as exc:
                log.warning("[%s] conexão abortada: %s", self.peer, exc)
                break
            op = str(header.get("op", "")).upper()
            try:
                handler = getattr(self, f"op_{op}", None)
                if handler is None:
                    send_msg(sock, {"ok": False, "error": "bad_request", "message": f"operação desconhecida: {op!r}"})
                    continue
                handler(header)
            except SDFSError as exc:
                log.warning("[%s] %s falhou: %s", self.peer, op, exc)
                try:
                    send_msg(sock, {"ok": False, "error": exc.code, "message": str(exc)})
                except OSError:
                    break
            except _Abort:
                break
            except (ConnectionClosed, OSError) as exc:
                log.warning("[%s] conexão perdida durante %s: %s", self.peer, op, exc)
                break

    def finish(self) -> None:
        log.info("[%s] desconectado", self.peer)

    # --------------------------------------------------------------- simples
    @property
    def storage(self) -> Storage:
        return self.server.owner.storage

    def op_HELLO(self, h: dict[str, Any]) -> None:
        send_msg(self.request, {"ok": True, "server": "sdfs", "protocol": protocol.PROTOCOL_VERSION})

    def op_PING(self, h: dict[str, Any]) -> None:
        send_msg(self.request, {"ok": True})

    def op_LIST(self, h: dict[str, Any]) -> None:
        revision, files = self.storage.list()
        send_msg(self.request, {"ok": True, "revision": revision, "files": files})

    def op_STAT(self, h: dict[str, Any]) -> None:
        send_msg(self.request, {"ok": True, "file": self.storage.stat(h.get("path", ""))})

    def op_DELETE(self, h: dict[str, Any]) -> None:
        base = h["base_sha256"] if "base_sha256" in h else ANY
        self.storage.delete(h.get("path", ""), base)
        log.info("[%s] removido: %s", self.peer, h.get("path"))
        send_msg(self.request, {"ok": True, "revision": self.storage.revision})

    # ---------------------------------------------------------------- upload
    def op_UPLOAD(self, h: dict[str, Any]) -> None:
        sock = self.request
        path = h.get("path", "")
        size, sha = h.get("size"), h.get("sha256")
        if not isinstance(size, int) or size < 0 or not isinstance(sha, str) or len(sha) != 64:
            send_msg(sock, {"ok": False, "error": "bad_request", "message": "size/sha256 inválidos"})
            return
        base = h["base_sha256"] if "base_sha256" in h else ANY
        part, offset = self.storage.begin_upload(path, size, sha, base)
        owner = self.server.owner
        if not owner.acquire_part(part):
            send_msg(sock, {"ok": False, "error": "busy", "message": "upload idêntico em andamento"})
            return
        try:
            if offset:
                log.info("[%s] retomando upload de %s a partir de %d/%d bytes", self.peer, path, offset, size)
            else:
                log.info("[%s] upload iniciado: %s (%d bytes)", self.peer, path, size)
            send_msg(sock, {"ok": True, "offset": offset})
            with open(part, "r+b") as f:
                f.seek(offset)
                while True:
                    try:
                        msg, payload = recv_msg(sock)
                    except (ConnectionClosed, ProtocolError, OSError) as exc:
                        f.flush()
                        log.warning(
                            "[%s] FALHA DETECTADA: upload de %s interrompido em %d/%d bytes (%s). "
                            "Parcial mantido para retomada.", self.peer, path, offset, size, exc)
                        raise _Abort() from exc
                    op = msg.get("op")
                    if op == "CHUNK":
                        if msg.get("offset") != offset:
                            send_msg(sock, {"ok": False, "error": "bad_offset", "offset": offset})
                            continue
                        if sha256_bytes(payload) != msg.get("sha256"):
                            log.warning("[%s] bloco corrompido em %s offset %d; pedindo retransmissão",
                                        self.peer, path, offset)
                            send_msg(sock, {"ok": False, "error": "chunk_hash_mismatch", "offset": offset})
                            continue
                        if offset + len(payload) > size:
                            send_msg(sock, {"ok": False, "error": "bad_request", "message": "excede tamanho declarado"})
                            continue
                        f.write(payload)
                        offset += len(payload)
                        send_msg(sock, {"ok": True, "offset": offset})
                    elif op == "COMMIT":
                        f.flush()
                        f.close()
                        entry = self.storage.commit_upload(path, part, size, sha, base)
                        log.info("[%s] upload concluído e verificado: %s v%d sha256=%s",
                                 self.peer, entry["path"], entry["version"], sha[:16])
                        send_msg(sock, {"ok": True, "file": entry, "revision": self.storage.revision})
                        return
                    elif op == "ABORT":
                        send_msg(sock, {"ok": True})
                        return
                    else:
                        send_msg(sock, {"ok": False, "error": "bad_request", "message": f"esperado CHUNK/COMMIT, veio {op!r}"})
        finally:
            owner.release_part(part)

    # -------------------------------------------------------------- download
    def op_DOWNLOAD(self, h: dict[str, Any]) -> None:
        sock = self.request
        offset = h.get("offset", 0)
        chunk_size = min(max(int(h.get("chunk_size") or protocol.DEFAULT_CHUNK_SIZE), 1), protocol.MAX_CHUNK_SIZE)
        entry, f = self.storage.open_for_read(h.get("path", ""))
        with f:
            if not isinstance(offset, int) or offset < 0 or offset > entry["size"]:
                offset = 0
            send_msg(sock, {"ok": True, "file": entry, "offset": offset})
            if offset:
                log.info("[%s] retomando download de %s a partir de %d/%d bytes",
                         self.peer, entry["path"], offset, entry["size"])
            f.seek(offset)
            index = offset // chunk_size
            faults = self.server.owner.faults
            while True:
                data = f.read(chunk_size)
                if not data:
                    break
                digest = sha256_bytes(data)
                if faults.take_corruption(index):
                    log.warning("[%s] (falha injetada) corrompendo bloco %d de %s", self.peer, index, entry["path"])
                    data = bytes([data[0] ^ 0xFF]) + data[1:]
                send_msg(sock, {"type": "chunk", "offset": offset, "sha256": digest}, data)
                offset += len(data)
                index += 1
            send_msg(sock, {"type": "end", "offset": offset})
            log.info("[%s] download enviado: %s (%d bytes)", self.peer, entry["path"], entry["size"])


class _Abort(Exception):
    pass


class _TCPServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    owner: "FileServer"


class FileServer:
    """Servidor de arquivos. Use :meth:`serve_forever` ou :meth:`start`."""

    def __init__(self, root: str, host: str = "0.0.0.0", port: int = 9000, *,
                 faults: ServerFaults | None = None, idle_timeout: float = 300.0):
        self.storage = Storage(root)
        self.faults = faults or ServerFaults()
        self.idle_timeout = idle_timeout
        self._parts: set[str] = set()
        self._parts_lock = threading.Lock()
        self._tcp = _TCPServer((host, port), _Handler)
        self._tcp.owner = self
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        return self._tcp.server_address[:2]

    def acquire_part(self, part) -> bool:
        with self._parts_lock:
            if str(part) in self._parts:
                return False
            self._parts.add(str(part))
            return True

    def release_part(self, part) -> None:
        with self._parts_lock:
            self._parts.discard(str(part))

    def serve_forever(self) -> None:
        host, port = self.address
        log.info("servidor SDFS ouvindo em %s:%d, diretório %s", host, port, self.storage.root)
        self._tcp.serve_forever(poll_interval=0.2)

    def start(self) -> "FileServer":
        """Inicia o servidor em uma thread de fundo (útil em testes)."""
        self._thread = threading.Thread(target=self.serve_forever, name="sdfs-server", daemon=True)
        self._thread.start()
        return self

    def shutdown(self) -> None:
        self._tcp.shutdown()
        self._tcp.server_close()
        if self._thread:
            self._thread.join(timeout=5)

    def __enter__(self) -> "FileServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.shutdown()
