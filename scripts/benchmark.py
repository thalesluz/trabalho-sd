#!/usr/bin/env python3
"""Mede a vazão de upload/download para vários tamanhos de arquivo e de bloco.

Uso: python scripts/benchmark.py [--sizes 1M,10M,50M] [--chunks 16K,64K,256K,1M]
Gera uma tabela em Markdown (útil para o relatório).
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sdfs import Client, FileServer  # noqa: E402
from sdfs.cli import _human, _parse_size  # noqa: E402
from sdfs.hashing import sha256_file  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="1M,10M,50M")
    ap.add_argument("--chunks", default="16K,64K,256K,1M")
    args = ap.parse_args()
    sizes = [_parse_size(s) for s in args.sizes.split(",")]
    chunks = [_parse_size(s) for s in args.chunks.split(",")]

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        with FileServer(str(tmp / "srv"), "127.0.0.1", 0) as srv:
            host, port = srv.address
            print("| Arquivo | Bloco | Upload (MiB/s) | Download (MiB/s) | Hash OK |")
            print("|---:|---:|---:|---:|:---:|")
            for size in sizes:
                src = tmp / f"src-{size}"
                src.write_bytes(os.urandom(size))
                for chunk in chunks:
                    with Client(host, port, chunk_size=chunk) as c:
                        up = c.upload(src, f"b/{size}-{chunk}")
                        dst = tmp / f"dst-{size}-{chunk}"
                        down = c.download(f"b/{size}-{chunk}", dst)
                    ok = sha256_file(dst) == sha256_file(src)
                    mib = size / 1024 / 1024
                    print(f"| {_human(size)} | {_human(chunk)} | {mib / max(up.seconds, 1e-9):.1f} | "
                          f"{mib / max(down.seconds, 1e-9):.1f} | {'✔' if ok else '✘'} |")
                    dst.unlink()


if __name__ == "__main__":
    main()
