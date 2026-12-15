"""Interface de linha de comando: ``python -m sdfs <comando> ...``."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path

from . import __version__
from .client import Client, ClientFaults
from .errors import SDFSError, SimulatedFailure
from .hashing import sha256_file
from .protocol import DEFAULT_CHUNK_SIZE
from .server import FileServer, ServerFaults
from .sync import SyncClient


def _human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GiB"


class _Progress:
    def __init__(self, enabled: bool):
        self.enabled = enabled and sys.stderr.isatty()
        self._last = 0.0

    def __call__(self, name: str, done: int, total: int) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        if done < total and now - self._last < 0.1:
            return
        self._last = now
        pct = 100.0 if total == 0 else 100.0 * done / total
        bar = "#" * int(pct / 4)
        sys.stderr.write(f"\r{name}: [{bar:<25}] {pct:5.1f}% {_human(done)}/{_human(total)}")
        if done >= total:
            sys.stderr.write("\n")
        sys.stderr.flush()


def _client(args: argparse.Namespace) -> Client:
    faults = ClientFaults(fail_after_bytes=args.fail_after_bytes,
                          corrupt_upload_chunks=set(args.corrupt_chunk or ()))
    return Client(args.host, args.port, chunk_size=args.chunk_size, faults=faults,
                  progress=_Progress(not args.quiet))


def cmd_server(args: argparse.Namespace) -> int:
    faults = ServerFaults(set(args.corrupt_download_chunk or ()))
    server = FileServer(args.root, args.bind, args.port, faults=faults)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_ls(args: argparse.Namespace) -> int:
    with _client(args) as c:
        revision, files = c.list()
    print(f"revisão do servidor: {revision}  ({len(files)} arquivo(s))")
    print(f"{'TAMANHO':>12}  {'VER':>3}  {'SHA-256':<16}  CAMINHO")
    for f in files:
        print(f"{_human(f['size']):>12}  {f['version']:>3}  {f['sha256'][:16]}  {f['path']}")
    return 0


def cmd_upload(args: argparse.Namespace) -> int:
    with _client(args) as c:
        for local in args.files:
            remote = args.remote if args.remote and len(args.files) == 1 else Path(local).name
            if args.remote and len(args.files) > 1:
                remote = f"{args.remote.rstrip('/')}/{Path(local).name}"
            r = c.upload(local, remote)
            extra = f", retomado de {_human(r.resumed_from)}" if r.resumed_from else ""
            extra += f", {r.retransmissions} bloco(s) retransmitido(s)" if r.retransmissions else ""
            print(f"enviado {local} -> {remote} ({_human(r.size)} em {r.seconds:.2f}s{extra})")
            print(f"  sha256 local    = {r.sha256}")
            print(f"  sha256 servidor = {r.file['sha256']}  [{'OK' if r.file['sha256'] == r.sha256 else 'DIFERENTE'}]")
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    with _client(args) as c:
        for remote in args.files:
            local = args.output if args.output and len(args.files) == 1 else Path(remote).name
            if args.output and len(args.files) > 1:
                local = os.path.join(args.output, Path(remote).name)
            r = c.download(remote, local)
            extra = f", retomado de {_human(r.resumed_from)}" if r.resumed_from else ""
            extra += f", {r.retransmissions} retomada(s) por bloco corrompido" if r.retransmissions else ""
            print(f"baixado {remote} -> {local} ({_human(r.size)} em {r.seconds:.2f}s{extra})")
            local_sha = sha256_file(local)
            print(f"  sha256 servidor = {r.sha256}")
            print(f"  sha256 local    = {local_sha}  [{'OK' if local_sha == r.sha256 else 'DIFERENTE'}]")
    return 0


def cmd_rm(args: argparse.Namespace) -> int:
    with _client(args) as c:
        for remote in args.files:
            c.delete(remote)
            print(f"removido {remote}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    sc = SyncClient(args.dir, lambda: _client(args), client_id=args.client_id, interval=args.interval)
    if args.once:
        report = sc.sync_once()
        print(report.summary())
        return 1 if report.errors else 0
    stop = threading.Event()
    try:
        sc.run_forever(stop)
    except KeyboardInterrupt:
        stop.set()
    return 0


def cmd_hash(args: argparse.Namespace) -> int:
    for f in args.files:
        print(f"{sha256_file(f)}  {f}")
    return 0


def cmd_gen(args: argparse.Namespace) -> int:
    """Gera um arquivo com bytes aleatórios do tamanho pedido (ex.: 10M)."""
    size = _parse_size(args.size)
    with open(args.file, "wb") as f:
        left = size
        while left:
            n = min(left, 1024 * 1024)
            f.write(os.urandom(n))
            left -= n
    print(f"gerado {args.file} ({_human(size)}) sha256={sha256_file(args.file)}")
    return 0


def _parse_size(s: str) -> int:
    s = s.strip().upper().rstrip("B").rstrip("I")
    mult = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}.get(s[-1:], 1)
    return int(float(s[:-1] if s[-1:] in "KMG" else s) * mult)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sdfs", description="Sistema Distribuído de Armazenamento e Sincronização de Arquivos")
    p.add_argument("--version", action="version", version=f"sdfs {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="logs detalhados")

    net = argparse.ArgumentParser(add_help=False)
    net.add_argument("--host", default=os.environ.get("SDFS_HOST", "127.0.0.1"), help="endereço do servidor (env SDFS_HOST)")
    net.add_argument("--port", type=int, default=int(os.environ.get("SDFS_PORT", "9000")), help="porta (env SDFS_PORT)")
    net.add_argument("--chunk-size", type=_parse_size, default=DEFAULT_CHUNK_SIZE, help="tamanho do bloco (ex.: 64K)")
    net.add_argument("-q", "--quiet", action="store_true", help="sem barra de progresso")
    net.add_argument("--fail-after-bytes", type=_parse_size, metavar="N",
                     help="[falha simulada] derruba a conexão após N bytes transferidos")
    net.add_argument("--corrupt-chunk", type=int, action="append", metavar="I",
                     help="[falha simulada] corrompe o bloco I do upload (uma vez)")

    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("server", help="inicia o servidor")
    s.add_argument("--root", default=os.environ.get("SDFS_ROOT", "./server-data"), help="diretório delimitado de armazenamento")
    s.add_argument("--bind", default="0.0.0.0")
    s.add_argument("--port", type=int, default=int(os.environ.get("SDFS_PORT", "9000")))
    s.add_argument("--corrupt-download-chunk", type=int, action="append", metavar="I",
                   help="[falha simulada] corrompe o bloco I do próximo download (uma vez)")
    s.set_defaults(func=cmd_server)

    s = sub.add_parser("ls", parents=[net], help="lista arquivos do servidor")
    s.set_defaults(func=cmd_ls)

    s = sub.add_parser("upload", parents=[net], help="envia arquivo(s)")
    s.add_argument("files", nargs="+")
    s.add_argument("-r", "--remote", help="caminho remoto (ou pasta, se vários arquivos)")
    s.set_defaults(func=cmd_upload)

    s = sub.add_parser("download", parents=[net], help="baixa arquivo(s)")
    s.add_argument("files", nargs="+")
    s.add_argument("-o", "--output", help="caminho local (ou pasta, se vários arquivos)")
    s.set_defaults(func=cmd_download)

    s = sub.add_parser("rm", parents=[net], help="remove arquivo(s) do servidor")
    s.add_argument("files", nargs="+")
    s.set_defaults(func=cmd_rm)

    s = sub.add_parser("sync", parents=[net], help="sincroniza um diretório local com o servidor")
    s.add_argument("dir")
    s.add_argument("--interval", type=float, default=5.0, help="segundos entre verificações periódicas")
    s.add_argument("--once", action="store_true", help="sincroniza uma vez (sob demanda) e sai")
    s.add_argument("--client-id", default=os.environ.get("SDFS_CLIENT_ID"), help="nome do cliente nos logs/conflitos")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("hash", help="mostra o SHA-256 de arquivos locais")
    s.add_argument("files", nargs="+")
    s.set_defaults(func=cmd_hash)

    s = sub.add_parser("gen", help="gera arquivo aleatório para testes (ex.: gen big.bin 50M)")
    s.add_argument("file")
    s.add_argument("size")
    s.set_defaults(func=cmd_gen)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    try:
        return args.func(args)
    except SimulatedFailure as exc:
        print(f"FALHA: {exc}. Execute o mesmo comando novamente para retomar.", file=sys.stderr)
        return 3
    except SDFSError as exc:
        print(f"erro ({exc.code}): {exc}", file=sys.stderr)
        return 2
    except (ConnectionError, OSError) as exc:
        print(f"erro de conexão: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
