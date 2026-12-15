"""Funções de hash (SHA-256) usadas para verificar integridade."""

from __future__ import annotations

import hashlib
import os

_READ_SIZE = 1024 * 1024


def sha256_bytes(data: bytes) -> str:
    """SHA-256 (hex) de um bloco de bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | os.PathLike[str]) -> str:
    """SHA-256 (hex) do conteúdo completo de um arquivo, lido em blocos."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(_READ_SIZE)
            if not block:
                break
            h.update(block)
    return h.hexdigest()
