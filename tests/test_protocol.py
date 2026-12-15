import socket
import struct

import pytest

from sdfs.protocol import ConnectionClosed, ProtocolError, encode_frame, recv_msg, send_msg


def test_roundtrip_header_and_payload():
    a, b = socket.socketpair()
    with a, b:
        send_msg(a, {"op": "CHUNK", "offset": 10, "nome": "ação"}, b"\x00\x01binary")
        header, payload = recv_msg(b)
    assert header == {"op": "CHUNK", "offset": 10, "nome": "ação"}
    assert payload == b"\x00\x01binary"


def test_truncated_frame_raises_connection_closed():
    a, b = socket.socketpair()
    frame = encode_frame({"op": "X"}, b"y" * 100)
    a.sendall(frame[:-10])
    a.close()
    with b, pytest.raises(ConnectionClosed):
        recv_msg(b)


def test_rejects_oversized_header():
    a, b = socket.socketpair()
    with a, b:
        a.sendall(struct.pack("!I", 50 * 1024 * 1024))
        with pytest.raises(ProtocolError):
            recv_msg(b)


def test_rejects_invalid_json():
    a, b = socket.socketpair()
    with a, b:
        a.sendall(struct.pack("!I", 5) + b"{oops")
        with pytest.raises(ProtocolError):
            recv_msg(b)
