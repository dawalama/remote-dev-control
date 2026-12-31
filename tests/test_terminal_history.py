"""Transcript storage is independent of the interactive screen and replay buffer."""
import asyncio
import os
import socket
from types import SimpleNamespace

from remote_dev_ctrl.server import terminal
from remote_dev_ctrl.server.app import get_terminal_output
from remote_dev_ctrl.server.pty_relay import PtyRelay
from remote_dev_ctrl.server.terminal_history import open_history, read_page


def test_history_pages_survive_clear_and_replay_rollover(monkeypatch):
    session = terminal.TerminalSession("demo", "demo", "sh", ".")
    manager = SimpleNamespace(get=lambda _: session)
    monkeypatch.setattr(terminal, "get_terminal_manager", lambda: manager)
    expected = [f"line {i} 界" for i in range(24000)]
    try:
        session.record_output(("\r\n".join(expected) + "\r\n").encode())
        assert session._total_bytes > session._buffer_max
        session._output_buffer.clear()
        session.record_output(b"\x1b[2J\x1b[Hlast\r\n")
        pages = []
        before = None
        while True:
            page = asyncio.run(get_terminal_output("demo", max_bytes=50000, before=before))
            assert not page["partial"]
            pages.append(page["output"])
            if not page["truncated"]:
                break
            assert before is None or page["start_byte"] < before
            before = page["start_byte"]
        assert len(pages) > 1
        assert [line for p in reversed(pages) for line in p.splitlines() if line] == expected + ["last"]
    finally:
        session.history.close()


def test_relay_history_follows_terminal_across_server_attachments(tmp_path):
    relay = PtyRelay("test", "sh", str(tmp_path), 80, 24, str(tmp_path))
    relay.history = open_history()
    try:
        relay._publish(b"start\n" + b"a" * 1_100_000)
        for i in range(2):
            client, server = socket.socketpair()
            with client, server:
                session = terminal.TerminalSession("demo", "demo", "sh", ".", _ctrl_sock=client)
                relay._handle_ctrl_message(server, b'{"type":"history_fd"}')
                session.attach_history({"history_fd": True})
                with session.history as file:
                    assert not os.get_inheritable(file.fileno())
                    session.record_output(relay.ring.read_all())
                    size = os.fstat(file.fileno()).st_size
                    assert size == 1_100_006 + i * 5
                    assert os.pread(file.fileno(), 6, 0) == b"start\n"
                    if i:
                        assert os.pread(file.fileno(), 5, size - 5) == b"next\n"
            relay._publish(b"next\n")
    finally:
        relay.history.close()
        relay.sel.close()


def test_history_pages_do_not_split_multibyte_characters():
    data = "界🙂café".encode() * 50
    with open_history() as file:
        file.write(data)
        end = len(data)
        chunks = []
        while end:
            start, chunk = read_page(file, end, 7)
            assert start < end
            chunks.append(chunk.decode())
            end = start
        assert "".join(reversed(chunks)).encode() == data


def test_legacy_relay_history_marked_partial():
    session = terminal.TerminalSession("test", "test", "sh", ".")
    session.attach_history({})
    session.record_output(b"replayed")
    with session.history as file:
        assert session.history_partial
        assert os.pread(file.fileno(), 8, 0) == b"replayed"


def test_clear_from_home_preserves_previous_answer():
    from remote_dev_ctrl.server.terminal_log import clean_terminal_log
    assert clean_terminal_log("earlier answer\x1b[H\x1b[Jnew answer") == "earlier answer\n\nnew answer"
