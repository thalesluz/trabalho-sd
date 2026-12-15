"""Cliente SDFS: listagem, upload, download e remoção de arquivos.

Transferência confiável
-----------------------
* Os arquivos trafegam em blocos (``chunk_size``), cada um acompanhado do seu
  SHA-256. Um bloco corrompido é detectado na hora:
    - no upload, o servidor responde ``chunk_hash_mismatch`` e o cliente
      retransmite o bloco;
    - no download, o cliente descarta a conexão e retoma do último bloco bom.
* Ao final, o SHA-256 do arquivo inteiro é comparado com o esperado.
* Interrupções (queda de conexão) deixam um arquivo parcial; a próxima
  tentativa continua do ponto em que parou (retomada).
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .errors import IntegrityError, SDFSError, SimulatedFailure, TransferError, error_from_code
from .hashing import sha256_bytes, sha256_file
from .protocol import (DEFAULT_CHUNK_SIZE, PROTOCOL_VERSION, ConnectionClosed, ProtocolError,
                       encode_frame, recv_msg, send_msg)

log = logging.getLogger("sdfs.client")

#: Sufixo dos arquivos parciais de download (retomada).
PART_SUFFIX = ".sdfs-part"

ProgressFn = Callable[[str, int, int], None]
_UNSET = object()


@dataclass
class ClientFaults:
    """Injeção de falhas no cliente (demonstração e testes).

    ``fail_after_bytes``: derruba a conexão depois de transferir N bytes de
    dados (simula queda de rede no meio de um upload/download).
    ``corrupt_upload_chunks``: índices de blocos que serão enviados
    corrompidos uma vez (o servidor deve pedir retransmissão).
    """

    fail_after_bytes: int | None = None
    corrupt_upload_chunks: set[int] = field(default_factory=set)


@dataclass
class TransferResult:
    path: str
    size: int
    sha256: str
    resumed_from: int = 0
    retransmissions: int = 0
    seconds: float = 0.0
    file: dict[str, Any] | None = None


class Client:
    def __init__(self, host: str = "127.0.0.1", port: int = 9000, *,
                 chunk_size: int = DEFAULT_CHUNK_SIZE, timeout: float = 30.0,
                 max_retries: int = 3, faults: ClientFaults | None = None,
                 progress: ProgressFn | None = None):
        self.host, self.port = host, port
        self.chunk_size = chunk_size
        self.timeout = timeout
        self.max_retries = max_retries
        self.faults = faults or ClientFaults()
        self.progress = progress
        self._sock: socket.socket | None = None
        self._bytes_moved = 0  # usado por fail_after_bytes

    # ------------------------------------------------------------- conexão
    def connect(self) -> None:
        if self._sock is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock
        resp = self._request({"op": "HELLO", "protocol": PROTOCOL_VERSION})
        if resp.get("protocol") != PROTOCOL_VERSION:
            self.close()
            raise TransferError(f"versão de protocolo incompatível: {resp.get('protocol')}")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self) -> "Client":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _conn(self) -> socket.socket:
        self.connect()
        assert self._sock is not None
        return self._sock

    def _request(self, header: dict[str, Any], payload: bytes = b"") -> dict[str, Any]:
        sock = self._conn()
        try:
            send_msg(sock, header, payload)
            resp, _ = recv_msg(sock)
        except (OSError, ProtocolError):
            self.close()
            raise
        return self._check(resp)

    @staticmethod
    def _check(resp: dict[str, Any]) -> dict[str, Any]:
        if not resp.get("ok"):
            raise error_from_code(resp.get("error", "error"), resp.get("message", resp.get("error", "")))
        return resp

    def _account(self, n: int) -> int | None:
        """Contabiliza bytes transferidos; retorna quantos bytes ainda podem
        passar antes da falha simulada (ou ``None`` se não há falha)."""
        limit = self.faults.fail_after_bytes
        if limit is None:
            return None
        return limit - self._bytes_moved

    def _simulate_drop(self, what: str) -> None:
        log.warning("(falha injetada) derrubando conexão durante %s após %d bytes", what, self._bytes_moved)
        self.faults.fail_after_bytes = None
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.close()
        raise SimulatedFailure(f"conexão interrompida (simulada) durante {what}")

    # ------------------------------------------------------------ operações
    def list(self) -> tuple[int, list[dict[str, Any]]]:
        resp = self._request({"op": "LIST"})
        return resp["revision"], resp["files"]

    def stat(self, path: str) -> dict[str, Any]:
        return self._request({"op": "STAT", "path": path})["file"]

    def delete(self, path: str, base_sha256: Any = _UNSET) -> int:
        h: dict[str, Any] = {"op": "DELETE", "path": path}
        if base_sha256 is not _UNSET:
            h["base_sha256"] = base_sha256
        return self._request(h)["revision"]

    # --------------------------------------------------------------- upload
    def upload(self, local: str | os.PathLike[str], remote: str | None = None, *,
               base_sha256: Any = _UNSET) -> TransferResult:
        """Envia ``local`` para ``remote``. Se houver um upload interrompido
        do mesmo conteúdo, continua de onde parou.

        ``base_sha256``: controle de concorrência otimista — o servidor só
        aceita se a versão atual tiver esse hash (``None`` = não existir)."""
        local = Path(local)
        remote = remote or local.name
        size = local.stat().st_size
        sha = sha256_file(local)
        start = time.monotonic()
        header: dict[str, Any] = {"op": "UPLOAD", "path": remote, "size": size, "sha256": sha}
        if base_sha256 is not _UNSET:
            header["base_sha256"] = base_sha256
        resp = self._request(header)
        offset = resumed = resp["offset"]
        if resumed:
            log.info("retomando upload de %s em %d/%d bytes", remote, resumed, size)
        retrans = 0
        index = 0
        sock = self._conn()
        try:
            with open(local, "rb") as f:
                f.seek(offset)
                while offset < size:
                    data = f.read(self.chunk_size)
                    if not data:
                        raise TransferError(f"{local} encolheu durante o upload")
                    digest = sha256_bytes(data)
                    attempt = 0
                    while True:
                        to_send = data
                        if index in self.faults.corrupt_upload_chunks:
                            self.faults.corrupt_upload_chunks.discard(index)
                            log.warning("(falha injetada) corrompendo bloco %d do upload", index)
                            to_send = bytes([data[0] ^ 0xFF]) + data[1:]
                        frame = encode_frame({"op": "CHUNK", "offset": offset, "sha256": digest}, to_send)
                        left = self._account(len(data))
                        if left is not None and left < len(data):
                            # envia só parte do frame e derruba a conexão
                            sock.sendall(frame[: max(0, len(frame) - len(data) + left)])
                            self._bytes_moved += max(left, 0)
                            self._simulate_drop(f"upload de {remote}")
                        sock.sendall(frame)
                        self._bytes_moved += len(data)
                        r, _ = recv_msg(sock)
                        if r.get("ok"):
                            break
                        if r.get("error") == "chunk_hash_mismatch" and attempt < self.max_retries:
                            attempt += 1
                            retrans += 1
                            log.warning("servidor detectou bloco corrompido (offset %d); retransmitindo (%d/%d)",
                                        offset, attempt, self.max_retries)
                            continue
                        raise error_from_code(r.get("error", "error"), r.get("message", str(r)))
                    offset = r["offset"]
                    index += 1
                    if self.progress:
                        self.progress(remote, offset, size)
            resp = self._request({"op": "COMMIT"})
        except (OSError, ProtocolError) as exc:
            self.close()
            if isinstance(exc, SimulatedFailure):
                raise
            raise TransferError(f"upload de {remote} interrompido em {offset}/{size} bytes: {exc}") from exc
        except SDFSError:
            self.close()
            raise
        if self.progress and size == 0:
            self.progress(remote, 0, 0)
        return TransferResult(remote, size, sha, resumed, retrans, time.monotonic() - start, resp["file"])

    # ------------------------------------------------------------- download
    @staticmethod
    def part_paths(local: Path) -> tuple[Path, Path]:
        part = local.with_name(f".{local.name}{PART_SUFFIX}")
        return part, part.with_name(part.name + ".json")

    def download(self, remote: str, local: str | os.PathLike[str] | None = None) -> TransferResult:
        """Baixa ``remote`` para ``local``. Retoma downloads interrompidos e
        tenta de novo (a partir do último bloco válido) se um bloco chegar
        corrompido."""
        local = Path(local) if local else Path(Path(remote).name)
        local.parent.mkdir(parents=True, exist_ok=True)
        part, meta = self.part_paths(local)
        start = time.monotonic()
        resumed_from: int | None = None
        retrans = 0
        while True:
            # Descobre de onde continuar: só reaproveita o parcial se ele é do
            # mesmo conteúdo (mesmo SHA-256) que está no servidor.
            offset = 0
            known_sha = None
            if part.exists() and meta.exists():
                try:
                    known_sha = json.loads(meta.read_text("utf-8")).get("sha256")
                    offset = part.stat().st_size
                except (OSError, json.JSONDecodeError):
                    offset = 0
            first_attempt = resumed_from is None
            if first_attempt:
                resumed_from = offset
            try:
                result = self._download_stream(remote, part, meta, offset, known_sha)
            except _ChunkCorrupted as exc:
                retrans += 1
                if retrans > self.max_retries:
                    raise TransferError(f"download de {remote}: blocos corrompidos demais") from exc
                log.warning("%s; retomando a partir do último bloco válido (%d/%d)", exc, retrans, self.max_retries)
                continue
            entry, first_offset = result
            if first_attempt:
                resumed_from = first_offset  # 0 se o parcial foi descartado
            break
        if sha256_file(part) != entry["sha256"]:
            part.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            raise IntegrityError(f"{remote}: SHA-256 final não confere; arquivo descartado")
        os.replace(part, local)
        meta.unlink(missing_ok=True)
        return TransferResult(remote, entry["size"], entry["sha256"], resumed_from or 0, retrans,
                              time.monotonic() - start, entry)

    def _download_stream(self, remote: str, part: Path, meta: Path, offset: int,
                         known_sha: str | None) -> tuple[dict[str, Any], int]:
        resp = self._request({"op": "DOWNLOAD", "path": remote, "offset": offset, "chunk_size": self.chunk_size})
        entry = resp["file"]
        if known_sha != entry["sha256"] and offset:
            # o arquivo mudou no servidor desde a tentativa anterior: recomeça
            log.info("%s mudou no servidor; descartando parcial", remote)
            self.close()
            part.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            return self._download_stream(remote, part, meta, 0, None)
        offset = resp["offset"]
        first = offset
        if offset:
            log.info("retomando download de %s em %d/%d bytes", remote, offset, entry["size"])
        meta.write_text(json.dumps({"path": remote, "sha256": entry["sha256"], "size": entry["size"]}), "utf-8")
        sock = self._conn()
        mode = "r+b" if part.exists() else "wb"
        try:
            with open(part, mode) as f:
                f.seek(offset)
                f.truncate()
                while True:
                    h, data = recv_msg(sock)
                    if h.get("type") == "end":
                        break
                    if h.get("type") != "chunk" or h.get("offset") != offset:
                        raise ProtocolError(f"mensagem inesperada no download: {h}")
                    if sha256_bytes(data) != h.get("sha256"):
                        f.flush()
                        self.close()
                        raise _ChunkCorrupted(f"bloco corrompido em {remote} offset {offset}")
                    left = self._account(len(data))
                    if left is not None and left < len(data):
                        f.write(data[: max(left, 0)])
                        f.flush()
                        self._bytes_moved += max(left, 0)
                        self._simulate_drop(f"download de {remote}")
                    f.write(data)
                    self._bytes_moved += len(data)
                    offset += len(data)
                    if self.progress:
                        self.progress(remote, offset, entry["size"])
        except (OSError, ProtocolError) as exc:
            self.close()
            if isinstance(exc, SimulatedFailure):
                raise
            raise TransferError(
                f"download de {remote} interrompido em {offset}/{entry['size']} bytes "
                f"(parcial mantido para retomada): {exc}") from exc
        return entry, first


class _ChunkCorrupted(Exception):
    pass


__all__ = ["Client", "ClientFaults", "TransferResult", "IntegrityError", "SimulatedFailure",
           "TransferError", "ConnectionClosed"]
