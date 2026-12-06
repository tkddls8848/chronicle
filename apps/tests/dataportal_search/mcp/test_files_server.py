"""MCP가 이 PC의 파일 서버(refinery)를 띄우고·재사용하고·내리는 계약 표.

새 파일로 둔 이유: 이 수명 관리(`mcp/files_server.py`)는 새 모듈이라 맞는 기존 계약 표가 없다.
진짜 하위 프로세스를 쓰되 서버 본체는 /health만 답하는 작은 가짜로 바꾼다(주소는 시험마다 빈 포트).
실제 파일 서버의 stdin 종료 동작은 마지막 시험이 임시 refinery 폴더로 확인한다.
"""

import asyncio
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest

from dataportal_search import config
from dataportal_search.mcp import files_server, server
from dataportal_search.mcp.files_server import FilesServer, FilesServerUnavailable

APPS = Path(__file__).resolve().parents[3]
# 가짜 서버가 신호 없이 기다리는 시간(실제는 35초). 신호 주기는 그 5분의 1.
SILENCE = 3.0

# /health와 생존 신호만 답하고, 실제 서버와 같은 `Presence`로 아무도 안 남으면 내려가는 가짜 파일 서버.
# 인자는 포트와 침묵 허용 시간(초). `/busy/start`·`/busy/stop`은 진행 중 요청(prepare)을 흉내 낸다.
FAKE_SERVER = r'''
import json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataportal_search.server import presence as presence_module
presence_module.TIMEOUT_SECONDS = float(sys.argv[2])
presence = presence_module.Presence()
class H(BaseHTTPRequestHandler):
    def reply(self):
        body = json.dumps({"ok": True, "service": "dataportal-files"}).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        self.reply()
    def do_POST(self):
        if self.path == "/busy/start":
            presence.request_started()
        elif self.path == "/busy/stop":
            presence.request_finished()
        else:
            presence.beat(self.path.rsplit("/", 1)[-1])
        self.reply()
    def do_DELETE(self):
        presence.leave(self.path.rsplit("/", 1)[-1])
        self.reply()
    def log_message(self, *args):
        pass
ThreadingHTTPServer.allow_reuse_address = False  # 윈도에서 같은 포트를 둘이 잡지 못하게(실제 서버도 그렇다)
httpd = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H)
def watch():
    while not presence.idle():
        time.sleep(0.1)
    httpd.shutdown()
threading.Thread(target=watch, daemon=True).start()
httpd.serve_forever()
'''


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def port(monkeypatch):
    number = free_port()
    monkeypatch.setattr(config, "FILES_PORT", number)
    monkeypatch.setattr(files_server, "command", lambda: [sys.executable, "-c", FAKE_SERVER, str(number), str(SILENCE)])
    monkeypatch.setattr(files_server, "HEARTBEAT_SECONDS", SILENCE / 5)
    monkeypatch.setenv("PYTHONPATH", str(APPS))
    yield number
    for process in SPAWNED:  # 시험이 실패해도 띄운 서버를 남기지 않는다.
        if process.poll() is None:
            process.kill()
        process.wait()
    SPAWNED.clear()


def answers(port) -> bool:
    try:
        return httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).json().get("ok") is True
    except (httpx.HTTPError, ValueError):
        return False


def wait_until(check, seconds=10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return check()


SPAWNED: list = []


class CountingPopen:
    def __init__(self):
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        self.kwargs = kwargs
        process = subprocess.Popen(*args, **kwargs)
        SPAWNED.append(process)
        return process


def post(port, path):
    httpx.post(f"http://127.0.0.1:{port}{path}", timeout=2)


async def attach(popen=None):
    """MCP 하나를 흉내 낸다. 같은 이벤트 루프 안에서 생존 신호가 계속 나가야 한다."""
    files = FilesServer(popen=popen or CountingPopen())
    await files.ensure()
    return files


def test_ensure_starts_a_detached_child_and_reuse_does_not_start_another(port):
    popen = CountingPopen()

    async def scenario():
        files = await attach(popen)
        await files.ensure()  # 확인이 끝난 서버는 다시 묻지도 띄우지도 않는다.
        return files

    files = asyncio.run(scenario())
    try:
        assert answers(port) and popen.calls == 1
    finally:
        files.close()
    assert wait_until(lambda: not answers(port))  # 떠남을 알렸고 남은 MCP가 없어 서버가 내려간다.


@pytest.mark.skipif(sys.platform != "win32", reason="콘솔 창은 윈도 이야기다")
def test_the_child_is_started_without_a_console_window(port):
    popen = CountingPopen()
    files = asyncio.run(attach(popen))
    try:
        flags = popen.kwargs["creationflags"]
        assert flags & subprocess.CREATE_NO_WINDOW
    finally:
        files.close()


def test_the_server_outlives_the_mcp_that_started_it_while_another_mcp_is_attached(port):
    async def scenario():
        first = await attach()
        second_popen = CountingPopen()
        second = await attach(second_popen)
        assert second_popen.calls == 0  # 둘째는 띄우지 않고 재사용한다.
        first.close()  # 띄운 쪽이 먼저 정상 종료
        await asyncio.sleep(SILENCE * 1.5)  # 침묵 허용 시간이 지나도 둘째가 신호를 보내는 동안은 산다.
        alive = answers(port)
        second.close()
        return alive

    assert asyncio.run(scenario())
    assert wait_until(lambda: not answers(port))  # 둘 다 떠나면 내려간다.


def test_a_client_that_stops_beating_is_dropped_and_the_server_goes_down(port):
    async def scenario():
        files = await attach()
        files._beating.cancel()  # MCP가 강제 종료돼 떠남도 알리지 못한 경우: 신호만 끊긴다.
        return files

    asyncio.run(scenario())
    assert answers(port)  # 신호가 막 끊겼다고 곧바로 내리지 않는다.
    assert wait_until(lambda: not answers(port), SILENCE * 6)


def test_the_server_stays_up_while_a_request_is_in_flight_even_without_clients(port):
    async def scenario():
        files = await attach()
        post(port, "/busy/start")  # prepare가 진행 중
        files.close()
        await asyncio.sleep(SILENCE * 1.5)
        alive = answers(port)
        post(port, "/busy/stop")
        return alive

    assert asyncio.run(scenario())
    assert wait_until(lambda: not answers(port), SILENCE * 6)


@pytest.mark.parametrize("spawned, beat, waited, idle", [
    (True, False, 36, True),    # MCP가 띄웠는데 첫 신호 전에 그 MCP가 죽었다
    (True, False, 30, False),   # 아직 기다리는 중
    (False, False, 3600, False),  # 터미널에서 직접 띄운 서버는 계속 돈다
    (True, True, 3600, False),  # 신호를 받은 서버는 신호가 살아 있는 한 산다(이 사례는 방금 신호)
])
def test_a_spawned_server_that_never_heard_from_an_mcp_goes_down(spawned, beat, waited, idle):
    from dataportal_search.server.presence import Presence
    now = [0.0]
    presence = Presence(clock=lambda: now[0], spawned=spawned)
    now[0] = waited
    if beat:
        presence.beat("a")
    assert presence.idle() is idle


def test_the_command_marks_the_child_as_spawned():
    assert "--spawned" in files_server.command()


def test_two_mcps_starting_at_once_share_one_server(port):
    popen = CountingPopen()

    async def scenario():
        first, second = await asyncio.gather(attach(popen), attach(popen))
        alive = answers(port)
        first.close()
        second.close()
        return alive

    assert asyncio.run(scenario())
    assert wait_until(lambda: not answers(port))
    # 둘 다 첫 확인에서 서버가 없어 띄웠지만 포트는 하나만 잡는다. 진 쪽은 이긴 쪽을 재사용한다.
    assert popen.calls >= 1


def test_another_program_on_the_port_is_not_mistaken_for_the_file_server(monkeypatch):
    class Foreign(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Foreign)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "FILES_PORT", httpd.server_address[1])
    popen = CountingPopen()
    try:
        with pytest.raises(FilesServerUnavailable, match="다른 프로그램"):
            asyncio.run(FilesServer(popen=popen).ensure())
    finally:
        httpd.shutdown()
    assert popen.calls == 0


def test_a_child_that_exits_during_startup_reports_its_error_output(monkeypatch):
    monkeypatch.setattr(config, "FILES_PORT", free_port())
    monkeypatch.setattr(files_server, "command", lambda: [sys.executable, "-c", "import sys; sys.stderr.write('boom-detail'); sys.exit(3)"])
    files = FilesServer()
    with pytest.raises(FilesServerUnavailable, match=r"코드 3.*boom-detail"):
        asyncio.run(files.ensure())


def test_files_request_restarts_once_when_the_server_went_away(monkeypatch):
    class Counting:
        def __init__(self):
            self.ensured = self.forgotten = 0

        async def ensure(self):
            self.ensured += 1

        def forget(self):
            self.forgotten += 1

    stub = Counting()
    monkeypatch.setattr(server, "_files_server", stub)
    attempts = []

    def handler(request):
        attempts.append(request.url.path)
        if len(attempts) == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"tables": []})

    monkeypatch.setattr(server, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert asyncio.run(server._files_request("GET", "/services/fileData_csv:1/tables")) == {"tables": []}
    assert (stub.ensured, stub.forgotten, len(attempts)) == (2, 1, 2)

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(server, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    with pytest.raises(server.SearchUnavailable, match="python -m dataportal_search.server.files"):
        asyncio.run(server._files_request("GET", "/services/fileData_csv:1/tables"))


def test_a_file_server_that_cannot_start_becomes_a_search_unavailable_error(monkeypatch):
    class Failing:
        async def ensure(self):
            raise FilesServerUnavailable("파일 서버가 시작 중에 종료됐습니다(코드 1).")

    monkeypatch.setattr(server, "_files_server", Failing())
    with pytest.raises(server.SearchUnavailable, match="시작 중에 종료"):
        asyncio.run(server._files_request("GET", "/services/fileData_csv:1/tables"))


def test_the_real_file_server_serves_a_health_marker_and_exits_when_its_last_client_leaves(monkeypatch, tmp_path):
    """실제 `server.files`를 임시 refinery 폴더·빈 포트로 띄운다. 운영 api_storage는 읽지도 쓰지도 않는다."""
    number = free_port()
    env = files_server.spawn_environment()
    env.update(REFINERY_STORAGE_DIR=str(tmp_path / "store"), REFINERY_SOURCE_DIR=str(tmp_path / "docs"),
               REFINERY_LEGACY_DIR=str(tmp_path / "legacy"), REFINERY_LOCAL_CSV_DIR=str(tmp_path / "csv"))
    code = ("from dataportal_search import config; config.FILES_PORT = %d; "
            "from dataportal_search.server.files import main; main([])" % number)
    process = subprocess.Popen([sys.executable, "-c", code], cwd=str(APPS), env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert wait_until(lambda: answers(number), 60)
        marker = httpx.get(f"http://127.0.0.1:{number}/health", timeout=5).json()
        assert marker == {"ok": True, "service": "dataportal-files", "files": "/data/files"}
        assert httpx.get(f"http://127.0.0.1:{number}/data/files/health", timeout=5).json()["ok"] is True
        assert httpx.get(f"http://127.0.0.1:{number}/data/search/health", timeout=5).status_code == 404
        post(number, "/clients/a")
        post(number, "/clients/b")
        httpx.delete(f"http://127.0.0.1:{number}/clients/a", timeout=5)
        time.sleep(4)  # 점검 주기(2초)를 두 번 넘겨도 b가 남아 있어 산다.
        assert process.poll() is None
        httpx.delete(f"http://127.0.0.1:{number}/clients/b", timeout=5)
        assert wait_until(lambda: process.poll() is not None, 20)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
    assert process.returncode == 0
