import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from anysolver_api import (
    AnySolver,
    AnySolverError,
    AnySolverExternalError,
    AnySolverInternalError,
    AnySolverNetworkError,
    AnySolverTimeoutError,
    anysolver,
)

TASK = {"type": "TurnstileTokenProxyLess", "websiteURL": "https://example.com", "websiteKey": "k"}
CREATED = {"errorId": 0, "taskId": "T1"}
PROCESSING = {"errorId": 0, "status": "processing", "taskId": "T1"}
READY = {
    "errorId": 0,
    "status": "ready",
    "taskId": "T1",
    "cost": 0.002,
    "provider": "SCTG",
    "solution": {"token": "tok"},
}
FAILED = {
    "errorId": 1,
    "status": "failed",
    "taskId": "T1",
    "errorCode": "CAPTCHA_UNSOLVABLE",
    "errorDescription": "Could not be solved.",
    "cost": 0,
}
RATE_LIMITED = {"errorId": 1, "errorCode": "RATE_LIMITED", "errorDescription": "Slow down."}
DROP = "drop"  # close the connection without a reply


class FakeAPI:
    """A local server that answers with `replies` in order, repeating the last one."""

    def __init__(self):
        self.replies = []
        self.requests = []
        self.headers = []
        self.connections = set()
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def handle_request(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                api.requests.append((self.command, self.path, json.loads(body) if body else None))
                api.headers.append(self.headers)
                api.connections.add(self.client_address)
                reply = api.replies.pop(0) if len(api.replies) > 1 else api.replies[0]
                if reply == DROP:
                    self.close_connection = True
                    return
                status, content = reply if isinstance(reply, tuple) else (200, reply)
                content = content if isinstance(content, bytes) else json.dumps(content).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            do_GET = do_POST = handle_request

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        # shutdown() waits for one poll, so a short one keeps the tests fast.
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    @property
    def paths(self):
        return [path for _, path, _ in self.requests]


class Clock:
    """Stands in for the time module, so waiting takes no real time."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def api(monkeypatch):
    fake = FakeAPI()
    monkeypatch.setattr(anysolver, "API_BASE", fake.url)
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(anysolver, "time", fake)
    monkeypatch.setattr(anysolver.random, "random", lambda: 0.0)
    return fake


@pytest.fixture
def solver():
    client = AnySolver("KEY")
    yield client
    client.session.close()


def test_solve_returns_solution(api, clock, solver):
    api.replies = [CREATED, PROCESSING, READY]
    settings = {"routing": {"mode": "autoCheapest"}}

    assert solver.solve(TASK, settings)["token"] == "tok"
    assert api.requests == [
        ("POST", "/createTask", {"clientKey": "KEY", "task": TASK, "settings": settings}),
        ("POST", "/getTaskResult", {"clientKey": "KEY", "taskId": "T1"}),
        ("POST", "/getTaskResult", {"clientKey": "KEY", "taskId": "T1"}),
    ]
    assert clock.sleeps == [5]
    # One connection for creating the task, and one shared by both polls.
    assert len(api.connections) == 2


def test_settings_left_out_when_not_given(api, solver):
    api.replies = [CREATED]
    assert solver.createTask(TASK) == "T1"
    assert api.requests[0][2] == {"clientKey": "KEY", "task": TASK}


def test_solve_full_returns_whole_result(api, clock, solver):
    api.replies = [CREATED, READY]
    assert solver.solveFull(TASK) == READY


def test_get_balance(api, solver):
    api.replies = [{"errorId": 0, "balance": 12.5}]
    assert solver.getBalance() == 12.5


# Waiting


def test_timeout_carries_task_id_and_can_be_resumed(api, clock, solver):
    api.replies = [CREATED, PROCESSING]
    with pytest.raises(AnySolverTimeoutError) as e:
        solver.solve(TASK, timeout=12, delay=5)
    assert e.value.task_id == "T1"
    # The last wait is cut short, and followed by one more check.
    assert clock.sleeps == [5, 5, 2]
    assert api.paths.count("/getTaskResult") == 4

    api.replies = [READY]
    assert solver.waitForResult(e.value.task_id) == READY


def test_default_timeout_is_three_minutes(api, clock, solver):
    api.replies = [CREATED, PROCESSING]
    with pytest.raises(AnySolverTimeoutError):
        solver.solve(TASK)
    assert clock.now == 180


def test_task_finishing_during_last_wait_is_returned(api, clock, solver):
    api.replies = [CREATED, PROCESSING, READY]
    assert solver.solve(TASK, timeout=3, delay=5) == {"token": "tok"}


@pytest.mark.parametrize("wait", [{"delay": 0}, {"delay": -1}, {"timeout": -1}])
@pytest.mark.parametrize("method", ["solve", "solveFull", "solveTask"])
def test_bad_wait_values_are_refused_before_creating_a_task(api, solver, method, wait):
    with pytest.raises(ValueError):
        getattr(solver, method)(TASK, **wait)
    assert api.requests == []


@pytest.mark.parametrize("problem", [RATE_LIMITED, DROP, (502, b"<html>"), (404, {"message": "x"})])
def test_polling_survives_temporary_errors(api, clock, solver, problem):
    api.replies = [CREATED, problem, problem, READY]
    assert solver.solve(TASK) == {"token": "tok"}
    assert clock.sleeps == [1, 2]


def test_polling_gives_up_after_repeated_errors(api, clock, solver):
    api.replies = [CREATED, RATE_LIMITED]
    with pytest.raises(AnySolverExternalError) as e:
        solver.solve(TASK)
    assert (e.value.code, e.value.task_id) == ("RATE_LIMITED", "T1")
    assert clock.sleeps == [1, 2, 4, 8]


def test_successful_poll_resets_the_error_count(api, clock, solver):
    api.replies = [CREATED, *[RATE_LIMITED] * 4, PROCESSING, *[RATE_LIMITED] * 4, READY]
    assert solver.solve(TASK) == {"token": "tok"}


def test_failed_task_is_not_polled_again(api, clock, solver):
    # INTERNAL_ERROR is temporary on a refused request, but final on a failed task.
    api.replies = [CREATED, {**FAILED, "errorId": 2, "errorCode": "INTERNAL_ERROR"}]
    with pytest.raises(AnySolverInternalError):
        solver.solve(TASK)
    assert api.paths == ["/createTask", "/getTaskResult"]


# Errors


def test_failed_task_error_details(api, clock, solver):
    api.replies = [CREATED, FAILED]
    with pytest.raises(AnySolverExternalError, match="CAPTCHA_UNSOLVABLE: Could not") as e:
        solver.solve(TASK)
    assert e.value.code == "CAPTCHA_UNSOLVABLE"
    assert e.value.description == "Could not be solved."
    assert e.value.task_id == "T1"
    assert e.value.cost == 0


def test_error_carries_the_whole_reply(api, clock, solver):
    failed = {
        **FAILED,
        "errorCode": "PROXY_BANNED",
        "provider": "SCTG",
        "usedProxy": {"index": 3, "host": "1.2.3.4"},
        "retry": {"totalAttempts": 1},
    }
    api.replies = [CREATED, failed]
    with pytest.raises(AnySolverExternalError) as e:
        solver.solve(TASK)
    assert e.value.result == failed


def test_error_without_a_reply_has_no_result(api, solver):
    api.replies = [DROP]
    with pytest.raises(AnySolverNetworkError) as e:
        solver.getBalance()
    assert e.value.result is None


def test_error_id_2_raises_internal_error(api, solver):
    api.replies = [{"errorId": 2, "errorCode": "VALIDATION_ERROR", "errorDescription": "Bad."}]
    with pytest.raises(AnySolverInternalError) as e:
        solver.createTask(TASK)
    assert e.value.code == "VALIDATION_ERROR"
    assert e.value.task_id is None


@pytest.mark.parametrize("method", ["solve", "solveTask"])
@pytest.mark.parametrize("problem", [DROP, RATE_LIMITED])
def test_creating_a_task_is_never_resent(api, clock, solver, method, problem):
    api.replies = [problem]
    with pytest.raises(AnySolverError):
        getattr(solver, method)(TASK)
    assert len(api.requests) == 1


@pytest.mark.parametrize(("method", "reply"), [("createTask", CREATED), ("solveTask", READY)])
def test_creating_a_task_does_not_reuse_an_idle_connection(api, solver, method, reply):
    api.replies = [{"errorId": 0, "balance": 1}]
    solver.getBalance()
    idle = set(api.connections)

    api.replies = [reply]
    getattr(solver, method)(TASK)
    assert len(api.connections - idle) == 1


def test_creating_a_task_keeps_session_settings(api, solver):
    api.replies = [CREATED]
    solver.session.proxies = {"http": api.url}
    solver.session.headers["X-Test"] = "1"
    solver.createTask(TASK)
    # A proxied request names the full URL instead of just the path.
    assert api.paths == [f"{api.url}/createTask"]
    assert api.headers[0]["X-Test"] == "1"


def test_network_error_is_also_a_requests_exception(api, solver):
    api.replies = [DROP]
    with pytest.raises(AnySolverNetworkError) as e:
        solver.getBalance()
    assert isinstance(e.value, requests.RequestException)
    assert isinstance(e.value.__cause__, requests.ConnectionError)


# solveTask


def test_solve_task_returns_result_in_one_request(api, solver):
    api.replies = [READY]
    assert solver.solveTask(TASK, {"statistics": True}) == READY
    body = {"clientKey": "KEY", "task": TASK, "settings": {"statistics": True}}
    assert api.requests == [("POST", "/solveTask", body)]


def test_solve_task_polls_when_still_processing(api, clock, solver):
    api.replies = [PROCESSING, PROCESSING, READY]
    assert solver.solveTask(TASK) == READY
    assert api.paths == ["/solveTask", "/getTaskResult", "/getTaskResult"]


def test_solve_task_raises_when_task_fails(api, solver):
    api.replies = [FAILED]
    with pytest.raises(AnySolverExternalError) as e:
        solver.solveTask(TASK)
    assert e.value.task_id == "T1"


@pytest.mark.parametrize(("request_timeout", "expected"), [(30, 90), (120, 120)])
def test_solve_task_waits_at_least_90_seconds(api, monkeypatch, request_timeout, expected):
    api.replies = [READY]
    solver = AnySolver("KEY", request_timeout=request_timeout)
    timeouts = []
    real_post = requests.Session.post

    def post(*args, **kwargs):
        timeouts.append(kwargs["timeout"])
        return real_post(*args, **kwargs)

    monkeypatch.setattr(requests.Session, "post", post)
    solver.solveTask(TASK)
    solver.getTaskResult("T1")
    assert timeouts == [expected, request_timeout]


# health


@pytest.mark.parametrize(
    ("reply", "healthy"),
    [((200, {"status": "ok"}), True), ((503, {"errorId": 1}), False), (DROP, False)],
)
def test_health(api, solver, reply, healthy):
    api.replies = [reply]
    assert solver.health() is healthy
    assert api.requests[0] == ("GET", "/health", None)
