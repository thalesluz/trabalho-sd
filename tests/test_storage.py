import os

import pytest

from sdfs.errors import ConflictError, InvalidPathError
from sdfs.storage import Storage, normalize_path


@pytest.mark.parametrize("bad", ["", "/etc/passwd", "../x", "a/../../x", "C:\\Windows", ".sdfs/manifest.json", "a/\x00b"])
def test_rejects_paths_outside_root(bad):
    with pytest.raises(InvalidPathError):
        normalize_path(bad)


def test_normalizes_paths():
    assert normalize_path("a//b/./c.txt") == "a/b/c.txt"
    assert normalize_path("dir\\file.txt") == "dir/file.txt"


def test_symlink_escape_blocked(tmp_path):
    st = Storage(tmp_path / "root")
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, tmp_path / "root" / "link")
    with pytest.raises(InvalidPathError):
        st.resolve("link/secret.txt")


def test_refresh_detects_external_changes(tmp_path):
    st = Storage(tmp_path / "root")
    rev0 = st.revision
    (tmp_path / "root" / "a.txt").write_text("1")
    rev1, files = st.list()
    assert rev1 > rev0 and [f["path"] for f in files] == ["a.txt"]
    assert files[0]["version"] == 1
    (tmp_path / "root" / "a.txt").write_text("22")
    rev2, files = st.list()
    assert rev2 > rev1 and files[0]["version"] == 2
    rev3, _ = st.list()
    assert rev3 == rev2  # nada mudou


def test_internal_dir_is_hidden(tmp_path):
    st = Storage(tmp_path / "root")
    _, files = st.list()
    assert files == []


def test_commit_checks_base_version(tmp_path):
    st = Storage(tmp_path / "root")
    (tmp_path / "root" / "a.txt").write_text("v1")
    part, _ = st.begin_upload("b.txt", 0, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
    with pytest.raises(ConflictError):
        st.begin_upload("a.txt", 0, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", base_sha256=None)
