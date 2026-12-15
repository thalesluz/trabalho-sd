"""Exceções compartilhadas entre servidor e cliente.

Cada exceção tem um ``code`` que também é usado no campo ``error`` das
respostas do protocolo, permitindo que o cliente reconstrua o erro.
"""

from __future__ import annotations


class SDFSError(Exception):
    code = "error"


class InvalidPathError(SDFSError, ValueError):
    """Caminho fora do diretório delimitado ou malformado."""

    code = "invalid_path"


class NotFoundError(SDFSError):
    code = "not_found"


class ConflictError(SDFSError):
    """O arquivo no servidor mudou desde a versão que o cliente conhecia."""

    code = "conflict"


class IntegrityError(SDFSError):
    """O hash SHA-256 calculado não confere com o esperado."""

    code = "hash_mismatch"


class TransferError(SDFSError):
    """Falha de transferência que não pôde ser recuperada."""

    code = "transfer_error"


class SimulatedFailure(ConnectionError):
    """Falha injetada de propósito (demonstração de interrupção)."""


_BY_CODE = {
    cls.code: cls
    for cls in (InvalidPathError, NotFoundError, ConflictError, IntegrityError, TransferError)
}


def error_from_code(code: str, message: str) -> SDFSError:
    """Reconstrói a exceção correspondente a um código de erro remoto."""
    cls = _BY_CODE.get(code, SDFSError)
    exc = cls(message)
    exc.code = code
    return exc
