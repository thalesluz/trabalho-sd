"""Armazenamento do servidor: diretório delimitado, manifesto e uploads parciais.

O servidor só enxerga arquivos dentro de ``root``. Metadados internos ficam em
``root/.sdfs/`` (invisível para os clientes):

* ``manifest.json`` – para cada arquivo: tamanho, SHA-256, versão e mtime,
  além de um número de *revisão* global que aumenta a cada alteração. Os
  clientes usam a revisão para perceber rapidamente que algo mudou.
* ``parts/`` – uploads em andamento/interrompidos. Um upload só aparece no
  diretório público depois que o hash completo é verificado (commit atômico
  via ``os.replace``).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

from .errors import ConflictError, IntegrityError, InvalidPathError, NotFoundError
from .hashing import sha256_bytes, sha256_file

log = logging.getLogger("sdfs.storage")

INTERNAL_DIR = ".sdfs"

#: Sentinela: "não verificar a versão base" (sem controle de concorrência).
ANY = object()


def normalize_path(path: str) -> str:
    """Normaliza um caminho relativo enviado pelo cliente.

    Rejeita caminhos absolutos, ``..``, componentes vazios e o diretório
    interno, garantindo que nenhuma operação escape do diretório delimitado.
    """
    if not isinstance(path, str) or not path.strip():
        raise InvalidPathError("caminho vazio")
    p = path.replace("\\", "/")
    if p.startswith("/") or (len(p) > 1 and p[1] == ":"):
        raise InvalidPathError(f"caminho absoluto não permitido: {path!r}")
    parts = [c for c in p.split("/") if c not in ("", ".")]
    if not parts:
        raise InvalidPathError("caminho vazio")
    for c in parts:
        if c == "..":
            raise InvalidPathError(f"'..' não permitido: {path!r}")
        if c == INTERNAL_DIR:
            raise InvalidPathError(f"diretório reservado: {path!r}")
        if "\x00" in c:
            raise InvalidPathError("caractere nulo no caminho")
    return str(PurePosixPath(*parts))


class Storage:
    """Diretório de armazenamento do servidor, seguro para várias threads."""

    def __init__(self, root: str | os.PathLike[str], part_max_age: float = 24 * 3600):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.internal = self.root / INTERNAL_DIR
        self.parts_dir = self.internal / "parts"
        self.parts_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.internal / "manifest.json"
        self._lock = threading.RLock()
        self._manifest: dict[str, Any] = {"revision": 0, "files": {}}
        if self.manifest_path.exists():
            try:
                self._manifest = json.loads(self.manifest_path.read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                log.warning("manifesto corrompido; será reconstruído")
        self._cleanup_parts(part_max_age)
        self.refresh()

    # ------------------------------------------------------------------ util
    def resolve(self, rel: str) -> Path:
        """Converte caminho relativo em absoluto, garantindo que fica em ``root``."""
        rel = normalize_path(rel)
        full = (self.root / rel).resolve()
        if full != self.root and self.root not in full.parents:
            raise InvalidPathError(f"caminho escapa do diretório: {rel!r}")
        return full

    def _save(self) -> None:
        tmp = self.manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._manifest, indent=1, sort_keys=True), "utf-8")
        os.replace(tmp, self.manifest_path)

    def _cleanup_parts(self, max_age: float) -> None:
        now = time.time()
        for p in self.parts_dir.iterdir():
            try:
                if now - p.stat().st_mtime > max_age:
                    p.unlink()
            except OSError:
                pass

    @property
    def revision(self) -> int:
        return int(self._manifest["revision"])

    # -------------------------------------------------------------- manifesto
    def refresh(self) -> bool:
        """Sincroniza o manifesto com o disco (detecta edições feitas direto
        no diretório do servidor). Retorna ``True`` se algo mudou."""
        with self._lock:
            files: dict[str, dict[str, Any]] = self._manifest["files"]
            seen: set[str] = set()
            changed = dirty = False
            for dirpath, dirnames, filenames in os.walk(self.root):
                if Path(dirpath) == self.root and INTERNAL_DIR in dirnames:
                    dirnames.remove(INTERNAL_DIR)
                for name in filenames:
                    full = Path(dirpath) / name
                    rel = full.relative_to(self.root).as_posix()
                    try:
                        st = full.stat()
                    except OSError:
                        continue
                    seen.add(rel)
                    entry = files.get(rel)
                    if entry and entry["size"] == st.st_size and entry["mtime_ns"] == st.st_mtime_ns:
                        continue
                    digest = sha256_file(full)
                    if entry and entry["sha256"] == digest:
                        entry["mtime_ns"] = st.st_mtime_ns
                        entry["mtime"] = st.st_mtime
                        dirty = True
                        continue
                    files[rel] = {
                        "path": rel,
                        "size": st.st_size,
                        "sha256": digest,
                        "mtime": st.st_mtime,
                        "mtime_ns": st.st_mtime_ns,
                        "version": (entry["version"] + 1) if entry else 1,
                    }
                    changed = True
            for rel in set(files) - seen:
                del files[rel]
                changed = True
            if changed:
                self._manifest["revision"] += 1
                log.info("alterações detectadas no disco; revisão %d", self.revision)
            if changed or dirty:
                self._save()
            return changed

    def list(self) -> tuple[int, list[dict[str, Any]]]:
        with self._lock:
            self.refresh()
            entries = [self._public(e) for _, e in sorted(self._manifest["files"].items())]
            return self.revision, entries

    def stat(self, rel: str) -> dict[str, Any]:
        rel = normalize_path(rel)
        with self._lock:
            self.refresh()
            entry = self._manifest["files"].get(rel)
            if entry is None:
                raise NotFoundError(f"arquivo não encontrado: {rel}")
            return self._public(entry)

    @staticmethod
    def _public(entry: dict[str, Any]) -> dict[str, Any]:
        return {k: entry[k] for k in ("path", "size", "sha256", "mtime", "version")}

    def _check_base(self, rel: str, base_sha256: Any) -> None:
        if base_sha256 is ANY:
            return
        current = self._manifest["files"].get(rel)
        current_sha = current["sha256"] if current else None
        if current_sha != base_sha256:
            raise ConflictError(
                f"{rel}: versão no servidor ({(current_sha or 'inexistente')[:12]}) "
                f"difere da base do cliente ({(base_sha256 or 'inexistente')[:12]})"
            )

    # ---------------------------------------------------------------- leitura
    def open_for_read(self, rel: str):
        """Abre o arquivo para leitura e retorna ``(entrada, arquivo)``.

        Feito sob o lock: como escritas usam ``os.replace``, o descritor aberto
        continua apontando para o conteúdo correspondente ao hash informado
        mesmo que o arquivo seja substituído durante o download."""
        rel = normalize_path(rel)
        with self._lock:
            self.refresh()
            entry = self._manifest["files"].get(rel)
            if entry is None:
                raise NotFoundError(f"arquivo não encontrado: {rel}")
            return self._public(entry), open(self.resolve(rel), "rb")

    # ----------------------------------------------------------------- upload
    def part_path(self, rel: str, sha256: str) -> Path:
        key = sha256_bytes(f"{rel}\n{sha256}".encode("utf-8"))[:40]
        return self.parts_dir / f"{key}.part"

    def begin_upload(self, rel: str, size: int, sha256: str, base_sha256: Any = ANY) -> tuple[Path, int]:
        """Prepara um upload. Retorna o arquivo parcial e o offset a partir do
        qual o cliente deve continuar (``> 0`` quando há retomada)."""
        rel = normalize_path(rel)
        self.resolve(rel)
        with self._lock:
            self.refresh()
            self._check_base(rel, base_sha256)
        part = self.part_path(rel, sha256)
        offset = part.stat().st_size if part.exists() else 0
        if offset > size:
            part.unlink()
            offset = 0
        if not part.exists():
            part.touch()
        return part, offset

    def commit_upload(self, rel: str, part: Path, size: int, sha256: str, base_sha256: Any = ANY) -> dict[str, Any]:
        """Verifica o arquivo parcial e o publica atomicamente."""
        rel = normalize_path(rel)
        actual_size = part.stat().st_size
        actual_sha = sha256_file(part)
        if actual_size != size or actual_sha != sha256:
            part.unlink(missing_ok=True)
            raise IntegrityError(
                f"{rel}: hash/tamanho não conferem (esperado {sha256[:12]}/{size} B, "
                f"recebido {actual_sha[:12]}/{actual_size} B); upload descartado"
            )
        dest = self.resolve(rel)
        with self._lock:
            self.refresh()
            try:
                self._check_base(rel, base_sha256)
            except ConflictError:
                part.unlink(missing_ok=True)
                raise
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part, dest)
            st = dest.stat()
            old = self._manifest["files"].get(rel)
            entry = {
                "path": rel,
                "size": st.st_size,
                "sha256": sha256,
                "mtime": st.st_mtime,
                "mtime_ns": st.st_mtime_ns,
                "version": (old["version"] + 1) if old else 1,
            }
            self._manifest["files"][rel] = entry
            self._manifest["revision"] += 1
            self._save()
            return self._public(entry)

    # ----------------------------------------------------------------- delete
    def delete(self, rel: str, base_sha256: Any = ANY) -> None:
        rel = normalize_path(rel)
        with self._lock:
            self.refresh()
            if rel not in self._manifest["files"]:
                raise NotFoundError(f"arquivo não encontrado: {rel}")
            self._check_base(rel, base_sha256)
            full = self.resolve(rel)
            full.unlink()
            parent = full.parent
            while parent != self.root:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
            del self._manifest["files"][rel]
            self._manifest["revision"] += 1
            self._save()
