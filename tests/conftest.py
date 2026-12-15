import os
from pathlib import Path

import pytest

from sdfs import Client, FileServer, ServerFaults

CHUNK = 16 * 1024  # blocos pequenos para exercitar muitos blocos nos testes


@pytest.fixture
def server(tmp_path):
    srv = FileServer(str(tmp_path / "server"), "127.0.0.1", 0, faults=ServerFaults())
    srv.start()
    yield srv
    srv.shutdown()


@pytest.fixture
def make_client(server):
    clients = []

    def factory(**kw):
        host, port = server.address
        kw.setdefault("chunk_size", CHUNK)
        c = Client(host, port, **kw)
        clients.append(c)
        return c

    yield factory
    for c in clients:
        c.close()


@pytest.fixture
def make_file(tmp_path):
    def factory(name: str, size: int) -> Path:
        p = tmp_path / "src" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(os.urandom(size))
        return p

    return factory
