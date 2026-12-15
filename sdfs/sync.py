"""Sincronização bidirecional de um diretório local com o servidor.

Algoritmo (por ciclo)
---------------------
Para cada caminho, compara três hashes:

* ``L`` – hash do arquivo local agora (ou ausente);
* ``R`` – hash no servidor agora (ou ausente);
* ``B`` – *base*: hash no momento da última sincronização bem-sucedida
  (guardado em ``.sdfs-sync/state.json``).

========================  =============================================
Situação                  Ação
========================  =============================================
L == R                    nada (apenas atualiza a base)
só L mudou (R == B)       envia (upload) — ou remove no servidor se L sumiu
só R mudou (L == B)       baixa (download) — ou remove local se R sumiu
ambos mudaram             conflito: a versão do servidor prevalece e a
                          local é preservada como ``nome (conflito ...)``
========================  =============================================

Uploads e remoções usam ``base_sha256`` (concorrência otimista): se outro
cliente alterou o arquivo no meio do caminho, o servidor recusa e o conflito
é resolvido no ciclo seguinte.

Os clientes descobrem alterações do servidor por *verificação periódica*
(``run_forever``) ou *sob demanda* (``sync_once``). A revisão global do
servidor evita trabalho quando nada mudou.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .client import PART_SUFFIX, Client
from .errors import ConflictError, NotFoundError, SDFSError
from .hashing import sha256_file
from .protocol import ProtocolError

log = logging.getLogger("sdfs.sync")

STATE_DIR = ".sdfs-sync"


@dataclass
class SyncReport:
    uploaded: list[str] = field(default_factory=list)
    downloaded: list[str] = field(default_factory=list)
    deleted_remote: list[str] = field(default_factory=list)
    deleted_local: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    revision: int = 0

    @property
    def changed(self) -> bool:
        return any((self.uploaded, self.downloaded, self.deleted_remote, self.deleted_local, self.conflicts))

    def summary(self) -> str:
        parts = []
        for label, items in (("enviados", self.uploaded), ("baixados", self.downloaded),
                             ("removidos no servidor", self.deleted_remote),
                             ("removidos localmente", self.deleted_local),
                             ("conflitos", self.conflicts), ("erros", self.errors)):
            if items:
                parts.append(f"{label}: {', '.join(items)}")
        return "; ".join(parts) or "nada a fazer"


class SyncClient:
    def __init__(self, local_dir: str | os.PathLike[str], client_factory: Callable[[], Client], *,
                 client_id: str | None = None, interval: float = 5.0):
        self.root = Path(local_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.client_factory = client_factory
        self.client_id = client_id or socket.gethostname()
        self.interval = interval
        self.state_dir = self.root / STATE_DIR
        self.state_dir.mkdir(exist_ok=True)
        self.state_path = self.state_dir / "state.json"
        self.state: dict[str, Any] = {"base": {}, "cache": {}, "revision": -1}
        if self.state_path.exists():
            try:
                self.state = json.loads(self.state_path.read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                log.warning("estado de sincronização corrompido; recomeçando")

    # ----------------------------------------------------------------- estado
    def _save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True), "utf-8")
        os.replace(tmp, self.state_path)

    def scan_local(self) -> dict[str, str]:
        """Hash de cada arquivo local (com cache por tamanho/mtime)."""
        cache: dict[str, list] = self.state.setdefault("cache", {})
        result: dict[str, str] = {}
        for dirpath, dirnames, filenames in os.walk(self.root):
            if Path(dirpath) == self.root and STATE_DIR in dirnames:
                dirnames.remove(STATE_DIR)
            for name in filenames:
                if name.endswith(PART_SUFFIX) or name.endswith(PART_SUFFIX + ".json"):
                    continue
                full = Path(dirpath) / name
                rel = full.relative_to(self.root).as_posix()
                try:
                    st = full.stat()
                except OSError:
                    continue
                c = cache.get(rel)
                if c and c[0] == st.st_size and c[1] == st.st_mtime_ns:
                    result[rel] = c[2]
                    continue
                digest = sha256_file(full)
                cache[rel] = [st.st_size, st.st_mtime_ns, digest]
                result[rel] = digest
        for rel in set(cache) - set(result):
            del cache[rel]
        return result

    def _conflict_name(self, rel: str) -> str:
        p = Path(rel)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        return p.with_name(f"{p.stem} (conflito {self.client_id} {stamp}){p.suffix}").as_posix()

    # ------------------------------------------------------------------ ciclo
    def sync_once(self) -> SyncReport:
        report = SyncReport()
        client = self.client_factory()
        try:
            revision, files = client.list()
            report.revision = revision
            remote = {f["path"]: f["sha256"] for f in files}
            local = self.scan_local()
            base: dict[str, str] = self.state.setdefault("base", {})

            for rel in sorted(set(remote) | set(local) | set(base)):
                L, R, B = local.get(rel), remote.get(rel), base.get(rel)
                try:
                    self._reconcile(client, rel, L, R, B, report)
                except ConflictError as exc:
                    log.warning("[%s] %s: conflito de concorrência (%s); será resolvido no próximo ciclo",
                                self.client_id, rel, exc)
                except (SDFSError, OSError, ProtocolError) as exc:
                    report.errors.append(rel)
                    log.error("[%s] %s: erro na sincronização: %s", self.client_id, rel, exc)
                    if isinstance(exc, (OSError, ProtocolError)):
                        client.close()
            self.state["revision"] = report.revision
            self._save_state()
        finally:
            client.close()
        if report.changed or report.errors:
            log.info("[%s] sincronização (rev %d): %s", self.client_id, report.revision, report.summary())
        return report

    def _reconcile(self, client: Client, rel: str, L: str | None, R: str | None, B: str | None,
                   report: SyncReport) -> None:
        base = self.state["base"]
        if L == R:
            if L is None:
                base.pop(rel, None)
            else:
                base[rel] = L
            return
        local_changed, remote_changed = L != B, R != B
        full = self.root / rel

        if local_changed and not remote_changed:
            if L is None:
                try:
                    client.delete(rel, base_sha256=R)
                except NotFoundError:
                    pass
                base.pop(rel, None)
                report.deleted_remote.append(rel)
                log.info("[%s] removido no servidor: %s", self.client_id, rel)
            else:
                res = client.upload(full, rel, base_sha256=R)
                base[rel] = res.sha256
                report.uploaded.append(rel)
                log.info("[%s] enviado: %s (%d bytes, sha256 %s)", self.client_id, rel, res.size, res.sha256[:12])
            return

        if remote_changed and not local_changed:
            if R is None:
                full.unlink(missing_ok=True)
                self._prune_dirs(full.parent)
                base.pop(rel, None)
                report.deleted_local.append(rel)
                log.info("[%s] removido localmente (apagado no servidor): %s", self.client_id, rel)
            else:
                self._download(client, rel, report)
            return

        # ambos mudaram -> conflito
        if L is None:  # apagado aqui, alterado lá: mantém a versão do servidor
            self._download(client, rel, report)
        elif R is None:  # alterado aqui, apagado lá: mantém a versão local
            res = client.upload(full, rel, base_sha256=None)
            base[rel] = res.sha256
            report.uploaded.append(rel)
        else:
            copy = self._conflict_name(rel)
            os.replace(full, self.root / copy)
            log.warning("[%s] CONFLITO em %s: versão local preservada como %s", self.client_id, rel, copy)
            report.conflicts.append(rel)
            self._download(client, rel, report)
            # a cópia de conflito é um arquivo novo e será enviada no próximo ciclo

    def _download(self, client: Client, rel: str, report: SyncReport) -> None:
        res = client.download(rel, self.root / rel)
        self.state["base"][rel] = res.sha256
        st = (self.root / rel).stat()
        self.state["cache"][rel] = [st.st_size, st.st_mtime_ns, res.sha256]
        report.downloaded.append(rel)
        log.info("[%s] baixado: %s (%d bytes, sha256 %s)", self.client_id, rel, res.size, res.sha256[:12])

    def _prune_dirs(self, d: Path) -> None:
        while d != self.root and self.root in d.parents:
            try:
                d.rmdir()
            except OSError:
                return
            d = d.parent

    # -------------------------------------------------------------- periódico
    def run_forever(self, stop: threading.Event | None = None) -> None:
        """Sincroniza a cada ``interval`` segundos até ``stop`` ser sinalizado."""
        stop = stop or threading.Event()
        log.info("[%s] sincronizando %s a cada %.1fs", self.client_id, self.root, self.interval)
        while not stop.is_set():
            try:
                self.sync_once()
            except (OSError, ProtocolError, SDFSError) as exc:
                log.error("[%s] servidor indisponível (%s); nova tentativa em %.1fs",
                          self.client_id, exc, self.interval)
            stop.wait(self.interval)
