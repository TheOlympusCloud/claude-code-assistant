"""The Echo plugin (live_voice/plugin), built for the PC, against a stand-in for hassmic's broker.

The broker's side follows the plugin SDK's PROTOCOL.md: HELLO -> WELCOME, CONFIG -> READY, then the "talk"
action with a call token and a key; CONNECT answered with a TCP socket to a stand-in app, CALL_OUT, CALL_LIVE
answered with the call's audio socket (SOCK_SEQPACKET, 644-byte packets), and CALL_END once the app hangs up.
Not the sandbox or the ARM build: those only an Echo shows.
"""

import array
import fcntl
import os
import shutil
import socket
import struct
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).parent.parent / "live_voice" / "plugin"
HELLO, WELCOME, CONFIG, READY, PING, PONG, STOP, OK, ERR = 1, 2, 4, 5, 6, 7, 8, 10, 11
CONNECT, ACTION, CALL_HANGUP, CALL_OUT, CALL_LIVE, CALL_END = 60, 93, 102, 103, 105, 106
REQUIRES = [("core", 1), ("call", 1), ("net.server", 1), ("ha.actions", 1)]
TOKEN = "0123456789abcdef0123456789abcdef"
KEY = "fedcba9876543210fedcba9876543210"
FRAME = 640


def s(text):
    b = text.encode()
    return struct.pack("<H", len(b)) + b


def msg(kind, mid, body=b""):
    return struct.pack("<HHI", kind, 0, mid) + body


def rs(b, at):
    (n,) = struct.unpack_from("<H", b, at)
    return b[at + 2 : at + 2 + n].decode(), at + 2 + n


def action(key):
    return msg(ACTION, 0, s("talk") + b"\x01" + s(TOKEN) + struct.pack("<H", 1) + s("key") + s(key))


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    if not shutil.which("cc"):
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("plugin") / "live-voice-host"
    subprocess.run(
        [
            "cc",
            "-O2",
            "-Wall",
            "-Werror",
            f"-I{PLUGIN / 'sdk'}",
            str(PLUGIN / "main.c"),
            str(PLUGIN / "sdk" / "hmplugin.c"),
            "-o",
            str(out),
        ],
        check=True,
    )
    return out


class Broker:
    def __init__(self, program):
        self.sock, plugin = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        fd = fcntl.fcntl(plugin.fileno(), fcntl.F_DUPFD, 10)  # never 3 itself: bash moves it to 3
        plugin.close()
        self.proc = subprocess.Popen(
            ["bash", "-c", f'exec "$0" 3<&{fd} {fd}<&-', str(program)],
            pass_fds=(fd,),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        os.close(fd)
        self.sock.settimeout(5)

    def get(self):
        """Return the next message but PONGs, as (type, id, body)."""
        while True:
            d = self.sock.recv(32768)
            assert d, "the plugin closed its control socket"
            kind, _, mid = struct.unpack_from("<HHI", d)
            if kind != PONG:
                return kind, mid, d[8:]

    def send(self, data, fd=None):
        if fd is None:
            self.sock.send(data)
        else:
            self.sock.sendmsg([data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))])

    def start(self):
        kind, mid, _ = self.get()
        assert kind == HELLO
        body = struct.pack("<I", 1) + s("Echo Dot 5") + s("echo-dot") + s("Echo") + s("")
        body += struct.pack("<H", len(REQUIRES)) + b"".join(s(n) + struct.pack("<H", v) for n, v in REQUIRES)
        self.send(msg(WELCOME, mid, body))
        self.send(msg(CONFIG, 0, struct.pack("<H", 1) + s("server") + s("192.0.2.10")))
        assert self.get()[0] == READY

    def close(self):
        if self.proc.poll() is None:
            self.send(msg(STOP, 0))
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        return self.proc.stderr.read().decode(errors="replace")


@pytest.fixture
def broker(program):
    b = Broker(program)
    b.start()
    yield b
    b.close()


def read_exactly(conn, n):
    data = b""
    while len(data) < n:
        chunk = conn.recv(n - len(data))
        assert chunk, f"closed after {len(data)} of {n} bytes"
        data += chunk
    return data


def test_a_conversation_moves_audio_both_ways_and_ends_when_the_app_hangs_up(broker):
    app = socket.create_server(("127.0.0.1", 0))
    broker.send(action(KEY))

    kind, mid, body = broker.get()
    assert (kind, body) == (CONNECT, b"\x05\x00" + s("") + struct.pack("<H", 0))  # net.server, entry 0, its port
    out = socket.create_connection(app.getsockname())
    broker.send(msg(OK, mid), out.fileno())
    out.close()
    conn, _ = app.accept()
    conn.settimeout(5)
    assert read_exactly(conn, 39) == f"LIVE1 {KEY}\n".encode()

    kind, mid, body = broker.get()
    assert kind == CALL_OUT
    token, at = rs(body, 0)
    assert (token, rs(body, at)[0]) == (TOKEN, "Live voice")
    broker.send(msg(OK, mid))

    kind, mid, body = broker.get()
    assert (kind, body) == (CALL_LIVE, s(""))
    media, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    broker.send(msg(OK, mid), theirs.fileno())
    theirs.close()
    media.settimeout(5)

    mic = [bytes([i]) * FRAME for i in range(1, 4)]
    for i, frame in enumerate(mic):
        media.send(struct.pack("<I", i) + frame)
    assert read_exactly(conn, 3 * FRAME) == b"".join(mic)

    voice = [bytes([0x10 + i]) * FRAME for i in range(2)]
    conn.sendall(voice[0] + voice[1][:100])  # a frame split across reads still arrives whole
    conn.sendall(voice[1][100:])
    got = [media.recv(1000), media.recv(1000)]
    assert got == [struct.pack("<I", 0) + voice[0], struct.pack("<I", 1) + voice[1]]

    conn.close()
    kind, mid, body = broker.get()
    assert (kind, body) == (CALL_END, b"\x01")  # RESULT_HUNG_UP
    broker.send(msg(OK, mid))
    assert "conversation ended" in broker.close()


def test_the_echo_hanging_up_closes_the_apps_side(broker):
    app = socket.create_server(("127.0.0.1", 0))
    broker.send(action(KEY))
    _, mid, _ = broker.get()
    out = socket.create_connection(app.getsockname())
    broker.send(msg(OK, mid), out.fileno())
    out.close()
    conn, _ = app.accept()
    conn.settimeout(5)
    _, mid, _ = broker.get()  # CALL_OUT
    broker.send(msg(OK, mid))
    _, mid, _ = broker.get()  # CALL_LIVE
    media, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    broker.send(msg(OK, mid), theirs.fileno())
    theirs.close()

    broker.send(msg(CALL_HANGUP, 0, b"\x01"))  # the action button
    read_exactly(conn, 39)
    assert conn.recv(10) == b""


def test_a_refused_call_places_nothing_and_closes_the_connection(broker):
    app = socket.create_server(("127.0.0.1", 0))
    broker.send(action(KEY))
    _, mid, _ = broker.get()
    out = socket.create_connection(app.getsockname())
    broker.send(msg(OK, mid), out.fileno())
    out.close()
    conn, _ = app.accept()
    conn.settimeout(5)
    _, mid, _ = broker.get()  # CALL_OUT
    broker.send(msg(ERR, mid, struct.pack("<H", 2)))  # DENIED: the microphones are off
    read_exactly(conn, 39)
    assert conn.recv(10) == b""
    assert "did not place the call (error 2" in broker.close()


@pytest.mark.parametrize("key", ["", "short", KEY.upper(), KEY + "\nLIVE1 x"])
def test_an_action_without_a_valid_key_connects_nowhere(broker, key):
    broker.send(action(key))
    broker.send(msg(PING, 9))  # answered after the action: nothing came in between
    broker.sock.settimeout(5)
    d = broker.sock.recv(32768)
    assert struct.unpack_from("<HHI", d) == (PONG, 0, 9)
    assert "refused, no valid key" in broker.close()
