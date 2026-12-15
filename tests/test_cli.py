"""Teste ponta-a-ponta usando a CLI em processos separados."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(*args, cwd, check=True):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    p = subprocess.run([sys.executable, "-m", "sdfs", *args], cwd=cwd, env=env,
                       capture_output=True, text=True, timeout=60)
    if check and p.returncode != 0:
        raise AssertionError(f"{args} -> {p.returncode}\n{p.stdout}\n{p.stderr}")
    return p


@pytest.fixture
def cli_server(tmp_path):
    port = free_port()
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    proc = subprocess.Popen([sys.executable, "-m", "sdfs", "server", "--root", str(tmp_path / "srv"),
                             "--bind", "127.0.0.1", "--port", str(port)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    yield port
    proc.terminate()
    proc.wait(timeout=5)


def test_cli_end_to_end(cli_server, tmp_path):
    port = str(cli_server)
    net = ["--port", port, "-q"]
    run("gen", "big.bin", "2M", cwd=tmp_path)
    p = run("upload", *net, "big.bin", "-r", "pasta/big.bin", "--fail-after-bytes", "700K", cwd=tmp_path, check=False)
    assert p.returncode == 3 and "FALHA" in p.stderr
    p = run("upload", *net, "big.bin", "-r", "pasta/big.bin", cwd=tmp_path)
    assert "retomado" in p.stdout and "[OK]" in p.stdout
    p = run("ls", *net, cwd=tmp_path)
    assert "pasta/big.bin" in p.stdout
    p = run("download", *net, "pasta/big.bin", "-o", "copia.bin", cwd=tmp_path)
    assert "[OK]" in p.stdout
    h1 = run("hash", "big.bin", cwd=tmp_path).stdout.split()[0]
    h2 = run("hash", "copia.bin", cwd=tmp_path).stdout.split()[0]
    assert h1 == h2
    run("rm", *net, "pasta/big.bin", cwd=tmp_path)
    assert "pasta/big.bin" not in run("ls", *net, cwd=tmp_path).stdout
