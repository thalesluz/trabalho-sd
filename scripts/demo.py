#!/usr/bin/env python3
"""Roteiro automático da demonstração do trabalho.

Executa, em processos separados (servidor + clientes), os três itens pedidos:

1. Transferir arquivos de tamanhos diferentes e verificar os hashes.
2. Alterar um arquivo em um cliente e mostrar a atualização no outro.
3. Interromper uma transferência e mostrar o comportamento do sistema
   (falha detectada + retomada), além da detecção de bloco corrompido.

Uso:
    python scripts/demo.py            # roda tudo direto
    python scripts/demo.py --pause    # espera ENTER entre as etapas (apresentação)
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUNBUFFERED="1")

BOLD, GREEN, YELLOW, RED, CYAN, RESET = ("\033[1m", "\033[32m", "\033[33m", "\033[31m", "\033[36m", "\033[0m") \
    if sys.stdout.isatty() else ("",) * 6


def title(text: str) -> None:
    print(f"\n{BOLD}{CYAN}{'=' * 70}\n {text}\n{'=' * 70}{RESET}")


def step(text: str) -> None:
    print(f"{BOLD}>>> {text}{RESET}")


def sdfs(*args: str, cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-m", "sdfs", *args]
    print(f"{YELLOW}$ sdfs {' '.join(args)}{RESET}")
    p = subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True)
    out = (p.stdout + p.stderr).strip()
    if out:
        print("\n".join("    " + line for line in out.splitlines()))
    if check and p.returncode != 0:
        sys.exit(f"{RED}comando falhou ({p.returncode}){RESET}")
    return p


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_port(port: int) -> None:
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.1)
    sys.exit("servidor não subiu")


def show_log(path: Path, contains: tuple[str, ...], since: int = 0) -> int:
    lines = path.read_text("utf-8", "replace").splitlines()
    for line in lines[since:]:
        if any(c in line for c in contains):
            print(f"    {RED if 'FALHA' in line or 'corromp' in line else ''}[log servidor] {line}{RESET}")
    return len(lines)


def wait_until(pred, timeout: float = 15.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.2)
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pause", action="store_true", help="espera ENTER entre etapas")
    ap.add_argument("--workdir", default=str(ROOT / "demo-run"))
    ap.add_argument("--big", default="30M", help="tamanho do arquivo grande (padrão 30M)")
    args = ap.parse_args()

    def pause() -> None:
        if args.pause:
            input(f"{CYAN}[ENTER para continuar]{RESET}")

    work = Path(args.workdir)
    shutil.rmtree(work, ignore_errors=True)
    (work / "cliente1").mkdir(parents=True)
    (work / "cliente2").mkdir()
    port = free_port()
    net = ["--port", str(port), "-q"]
    server_log = work / "servidor.log"
    procs: list[subprocess.Popen] = []

    try:
        title("0. Subindo o servidor")
        srv = subprocess.Popen([sys.executable, "-m", "sdfs", "server", "--root", str(work / "servidor"),
                                "--bind", "127.0.0.1", "--port", str(port)],
                               env=ENV, stdout=open(server_log, "w"), stderr=subprocess.STDOUT)
        procs.append(srv)
        wait_port(port)
        print(f"    servidor em 127.0.0.1:{port}, diretório delimitado: {work / 'servidor'}")
        pause()

        # ------------------------------------------------------------------ 1
        title("1. Arquivos de tamanhos diferentes + verificação de hash")
        c1, c2 = work / "cliente1", work / "cliente2"
        for name, size in (("vazio.bin", "0"), ("pequeno.bin", "1K"), ("medio.bin", "1M"), ("grande.bin", args.big)):
            sdfs("gen", name, size, cwd=c1)
        step("Upload do cliente 1 (em blocos de 64 KiB, cada bloco com SHA-256)")
        sdfs("upload", *net, "vazio.bin", "pequeno.bin", "medio.bin", "grande.bin", "-r", "transferencias", cwd=c1)
        step("Listagem do servidor")
        sdfs("ls", *net, cwd=c2)
        step("Download no cliente 2 e comparação dos hashes")
        sdfs("download", *net, "transferencias/vazio.bin", "transferencias/pequeno.bin",
             "transferencias/medio.bin", "transferencias/grande.bin", "-o", ".", cwd=c2)
        sdfs("hash", "vazio.bin", "pequeno.bin", "medio.bin", "grande.bin", cwd=c1)
        sdfs("hash", "vazio.bin", "pequeno.bin", "medio.bin", "grande.bin", cwd=c2)
        pause()

        # ------------------------------------------------------------------ 2
        title("2. Sincronização: alterar em um cliente, ver a atualização no outro")
        a, b = work / "sync-A", work / "sync-B"
        a.mkdir(), b.mkdir()
        for name, d in (("A", a), ("B", b)):
            procs.append(subprocess.Popen(
                [sys.executable, "-m", "sdfs", "sync", str(d), *net, "--interval", "1", "--client-id", name],
                env=ENV, stdout=open(work / f"sync-{name}.log", "w"), stderr=subprocess.STDOUT))
        print("    dois clientes de sincronização rodando (verificação periódica a cada 1 s)")
        wait_until(lambda: (b / "transferencias" / "medio.bin").exists(), 30)
        print(f"    B recebeu os arquivos já existentes no servidor: "
              f"{sorted(p.relative_to(b).as_posix() for p in b.rglob('*.bin'))}")

        step("Cliente A cria relatorio.txt")
        (a / "relatorio.txt").write_text("Versão 1 escrita no cliente A\n", "utf-8")
        ok = wait_until(lambda: (b / "relatorio.txt").exists())
        print(f"    B: {(b / 'relatorio.txt').read_text('utf-8').strip() if ok else 'NÃO CHEGOU'}")

        step("Cliente A altera relatorio.txt")
        (a / "relatorio.txt").write_text("Versão 2 — alterada no cliente A\n", "utf-8")
        ok = wait_until(lambda: "Versão 2" in (b / "relatorio.txt").read_text("utf-8"))
        print(f"    B: {(b / 'relatorio.txt').read_text('utf-8').strip() if ok else 'NÃO ATUALIZOU'}")

        step("Cliente B altera o mesmo arquivo (caminho inverso)")
        (b / "relatorio.txt").write_text("Versão 3 — alterada no cliente B\n", "utf-8")
        ok = wait_until(lambda: "Versão 3" in (a / "relatorio.txt").read_text("utf-8"))
        print(f"    A: {(a / 'relatorio.txt').read_text('utf-8').strip() if ok else 'NÃO ATUALIZOU'}")
        sdfs("hash", "relatorio.txt", cwd=a)
        sdfs("hash", "relatorio.txt", cwd=b)
        pause()

        # ------------------------------------------------------------------ 3
        title("3. Interrupção de transferência: falha detectada e retomada")
        mark = show_log(server_log, ())
        step("Upload de grande.bin com queda simulada da conexão após 40% dos bytes")
        big_bytes = (c1 / "grande.bin").stat().st_size
        cut = str(int(big_bytes * 0.4))
        sdfs("upload", *net, "grande.bin", "-r", "interrompido/grande.bin", "--fail-after-bytes", cut, cwd=c1, check=False)
        time.sleep(0.3)
        mark = show_log(server_log, ("FALHA", "interromp"), mark)
        step("O arquivo incompleto NÃO aparece no servidor (só é publicado após verificar o hash):")
        sdfs("ls", *net, cwd=c1)
        step("Repetindo o comando: o upload é retomado de onde parou")
        sdfs("upload", *net, "grande.bin", "-r", "interrompido/grande.bin", cwd=c1)
        mark = show_log(server_log, ("retomando", "concluído"), mark)

        step("Download interrompido e retomado")
        sdfs("download", *net, "interrompido/grande.bin", "-o", "grande-copia.bin",
             "--fail-after-bytes", cut, cwd=c2, check=False)
        sdfs("download", *net, "interrompido/grande.bin", "-o", "grande-copia.bin", cwd=c2)

        step("Bloco corrompido no caminho: servidor detecta pelo hash do bloco e pede retransmissão")
        sdfs("upload", *net, "medio.bin", "-r", "corrompido/medio.bin", "--corrupt-chunk", "3", cwd=c1)
        show_log(server_log, ("corrompido", "retransmiss"), mark)
        pause()

        title("Fim da demonstração")
        print(f"    logs: {server_log}, {work / 'sync-A.log'}, {work / 'sync-B.log'}")
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
