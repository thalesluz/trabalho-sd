"""Upload/download em blocos, integridade por hash e recuperação de falhas."""

import pytest

from sdfs import ClientFaults
from sdfs.errors import IntegrityError, InvalidPathError, NotFoundError, SimulatedFailure
from sdfs.hashing import sha256_file

from .conftest import CHUNK

SIZES = [0, 1, 1000, CHUNK - 1, CHUNK, CHUNK + 1, 10 * CHUNK + 123, 3 * 1024 * 1024]


@pytest.mark.parametrize("size", SIZES)
def test_upload_download_various_sizes(make_client, make_file, tmp_path, size):
    src = make_file(f"f{size}.bin", size)
    c = make_client()
    up = c.upload(src, f"dados/f{size}.bin")
    assert up.sha256 == sha256_file(src)
    assert up.file["sha256"] == up.sha256 and up.file["size"] == size

    dst = tmp_path / "dst" / f"f{size}.bin"
    down = c.download(f"dados/f{size}.bin", dst)
    assert sha256_file(dst) == sha256_file(src) == down.sha256
    assert not list(dst.parent.glob(".*sdfs-part*"))  # parciais limpos


def test_list_shows_files_with_hash_and_revision(make_client, make_file):
    c = make_client()
    rev0, files = c.list()
    assert files == []
    a = make_file("a.txt", 10)
    c.upload(a, "a.txt")
    c.upload(a, "sub/a.txt")
    rev1, files = c.list()
    assert rev1 > rev0
    assert [f["path"] for f in files] == ["a.txt", "sub/a.txt"]
    assert all(f["sha256"] == sha256_file(a) for f in files)


def test_overwrite_increments_version(make_client, make_file):
    c = make_client()
    c.upload(make_file("a", 100), "x")
    r = c.upload(make_file("b", 200), "x")
    assert r.file["version"] == 2 and r.file["size"] == 200


def test_delete(make_client, make_file):
    c = make_client()
    c.upload(make_file("a", 5), "d/a")
    c.delete("d/a")
    assert c.list()[1] == []
    with pytest.raises(NotFoundError):
        c.delete("d/a")


def test_path_traversal_rejected(make_client, make_file):
    c = make_client()
    with pytest.raises(InvalidPathError):
        c.upload(make_file("a", 5), "../fora.txt")
    with pytest.raises(InvalidPathError):
        c.download("../../etc/passwd", "x")


def test_download_missing_file(make_client, tmp_path):
    with pytest.raises(NotFoundError):
        make_client().download("nao-existe", tmp_path / "x")


# --------------------------------------------------------------- integridade
def test_corrupted_upload_chunk_is_retransmitted(make_client, make_file):
    src = make_file("a.bin", 5 * CHUNK)
    c = make_client(faults=ClientFaults(corrupt_upload_chunks={2}))
    r = c.upload(src, "a.bin")
    assert r.retransmissions == 1
    assert c.stat("a.bin")["sha256"] == sha256_file(src)


def test_corrupted_download_chunk_is_detected_and_recovered(server, make_client, make_file, tmp_path):
    src = make_file("a.bin", 5 * CHUNK)
    c = make_client()
    c.upload(src, "a.bin")
    server.faults.corrupt_download_chunks = {3}
    r = c.download("a.bin", tmp_path / "out.bin")
    assert r.retransmissions == 1
    assert r.resumed_from == 0
    assert sha256_file(tmp_path / "out.bin") == sha256_file(src)


def test_server_rejects_file_with_wrong_hash(server, make_client, make_file):
    """Se o hash final não confere, o arquivo não é publicado."""
    src = make_file("a.bin", 3 * CHUNK)
    c = make_client()
    import sdfs.client as client_mod

    real = client_mod.sha256_file
    client_mod.sha256_file = lambda p: "0" * 64  # cliente "declara" hash errado
    try:
        with pytest.raises(IntegrityError):
            c.upload(src, "a.bin")
    finally:
        client_mod.sha256_file = real
    assert make_client().list()[1] == []
    assert list(server.storage.parts_dir.iterdir()) == []


# ---------------------------------------------------------------- interrupção
def test_interrupted_upload_resumes(server, make_client, make_file):
    src = make_file("big.bin", 20 * CHUNK + 7)
    c = make_client(faults=ClientFaults(fail_after_bytes=7 * CHUNK + 100))
    with pytest.raises(SimulatedFailure):
        c.upload(src, "big.bin")
    # arquivo incompleto NÃO aparece na listagem
    assert make_client().list()[1] == []

    r = make_client().upload(src, "big.bin")
    assert r.resumed_from == 7 * CHUNK  # apenas blocos completos/verificados foram mantidos
    assert make_client().stat("big.bin")["sha256"] == sha256_file(src)


def test_interrupted_download_resumes(make_client, make_file, tmp_path):
    src = make_file("big.bin", 20 * CHUNK + 7)
    make_client().upload(src, "big.bin")
    dst = tmp_path / "out" / "big.bin"
    with pytest.raises(SimulatedFailure):
        make_client(faults=ClientFaults(fail_after_bytes=5 * CHUNK + 10)).download("big.bin", dst)
    assert not dst.exists()  # só o parcial existe

    r = make_client().download("big.bin", dst)
    assert r.resumed_from == 5 * CHUNK + 10
    assert sha256_file(dst) == sha256_file(src)


def test_download_restarts_if_file_changed_on_server(make_client, make_file, tmp_path):
    make_client().upload(make_file("v1", 10 * CHUNK), "f")
    dst = tmp_path / "f"
    with pytest.raises(SimulatedFailure):
        make_client(faults=ClientFaults(fail_after_bytes=3 * CHUNK)).download("f", dst)
    v2 = make_file("v2", 8 * CHUNK)
    make_client().upload(v2, "f")
    r = make_client().download("f", dst)
    assert r.resumed_from == 0
    assert sha256_file(dst) == sha256_file(v2)


def test_concurrent_clients(make_client, make_file, tmp_path):
    import threading

    files = [make_file(f"c{i}", 50 * 1024 + i) for i in range(8)]
    errors = []

    def worker(i):
        try:
            c = make_client()
            c.upload(files[i], f"c{i}")
            c.download(f"c{i}", tmp_path / "cc" / f"c{i}")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    for i in range(8):
        assert sha256_file(tmp_path / "cc" / f"c{i}") == sha256_file(files[i])
