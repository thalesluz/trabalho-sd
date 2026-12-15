"""Sincronização entre dois (ou mais) clientes através do servidor."""

import threading
import time

import pytest

from sdfs import Client, SyncClient
from sdfs.hashing import sha256_file

from .conftest import CHUNK


@pytest.fixture
def make_sync(server, tmp_path):
    def factory(name: str, interval: float = 0.1) -> SyncClient:
        host, port = server.address
        return SyncClient(tmp_path / name, lambda: Client(host, port, chunk_size=CHUNK),
                          client_id=name, interval=interval)

    return factory


def files_of(sc: SyncClient) -> dict:
    return {p: sha256_file(sc.root / p) for p in sc.scan_local()}


def test_new_file_propagates_to_other_client(make_sync):
    a, b = make_sync("A"), make_sync("B")
    (a.root / "docs").mkdir()
    (a.root / "docs" / "nota.txt").write_text("olá do A")
    r = a.sync_once()
    assert r.uploaded == ["docs/nota.txt"]
    r = b.sync_once()
    assert r.downloaded == ["docs/nota.txt"]
    assert (b.root / "docs" / "nota.txt").read_text() == "olá do A"


def test_edit_propagates_both_ways(make_sync):
    a, b = make_sync("A"), make_sync("B")
    (a.root / "f.txt").write_text("v1")
    a.sync_once(); b.sync_once()
    (b.root / "f.txt").write_text("v2 editado no B")
    assert b.sync_once().uploaded == ["f.txt"]
    assert a.sync_once().downloaded == ["f.txt"]
    assert (a.root / "f.txt").read_text() == "v2 editado no B"
    # nada mais a fazer
    assert not a.sync_once().changed and not b.sync_once().changed


def test_three_clients_converge(make_sync, make_file):
    cs = [make_sync(n) for n in "ABC"]
    (cs[0].root / "a.bin").write_bytes(make_file("a", 4 * CHUNK + 5).read_bytes())
    (cs[1].root / "b.bin").write_bytes(make_file("b", 3).read_bytes())
    (cs[2].root / "c.bin").write_bytes(b"")
    for _ in range(2):
        for c in cs:
            c.sync_once()
    assert files_of(cs[0]) == files_of(cs[1]) == files_of(cs[2])
    assert set(files_of(cs[0])) == {"a.bin", "b.bin", "c.bin"}


def test_delete_propagates(make_sync):
    a, b = make_sync("A"), make_sync("B")
    (a.root / "x.txt").write_text("x")
    a.sync_once(); b.sync_once()
    (b.root / "x.txt").unlink()
    assert b.sync_once().deleted_remote == ["x.txt"]
    assert a.sync_once().deleted_local == ["x.txt"]
    assert not (a.root / "x.txt").exists()


def test_server_side_change_reaches_clients(server, make_sync):
    a, b = make_sync("A"), make_sync("B")
    (server.storage.root / "do-servidor.txt").write_text("criado direto no servidor")
    assert a.sync_once().downloaded == ["do-servidor.txt"]
    assert b.sync_once().downloaded == ["do-servidor.txt"]


def test_conflict_keeps_both_versions(make_sync):
    a, b = make_sync("A"), make_sync("B")
    (a.root / "c.txt").write_text("base")
    a.sync_once(); b.sync_once()
    (a.root / "c.txt").write_text("versão do A")
    (b.root / "c.txt").write_text("versão do B")
    a.sync_once()             # A chega primeiro
    r = b.sync_once()         # B detecta conflito
    assert r.conflicts == ["c.txt"]
    assert (b.root / "c.txt").read_text() == "versão do A"
    copies = [p for p in b.scan_local() if "conflito B" in p]
    assert len(copies) == 1 and (b.root / copies[0]).read_text() == "versão do B"
    b.sync_once(); a.sync_once()  # a cópia de conflito também é propagada
    assert files_of(a) == files_of(b)


def test_periodic_sync_in_background(make_sync):
    a, b = make_sync("A", 0.1), make_sync("B", 0.1)
    stop = threading.Event()
    threads = [threading.Thread(target=s.run_forever, args=(stop,), daemon=True) for s in (a, b)]
    for t in threads:
        t.start()
    try:
        (a.root / "auto.txt").write_text("periódico")
        deadline = time.time() + 5
        while time.time() < deadline and not (b.root / "auto.txt").exists():
            time.sleep(0.05)
        assert (b.root / "auto.txt").read_text() == "periódico"
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=2)


def test_sync_survives_server_down(tmp_path):
    sc = SyncClient(tmp_path / "A", lambda: Client("127.0.0.1", 1, timeout=0.5), client_id="A")
    with pytest.raises(OSError):
        sc.sync_once()
