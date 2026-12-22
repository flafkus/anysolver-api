import random
import time
from typing import Any

import requests

from anysolver_api.exceptions import (
    AnySolverError,
    AnySolverExternalError,
    AnySolverInternalError,
    AnySolverNetworkError,
    AnySolverTimeoutError,
)

API_BASE = "https://api.anysolver.com"

# Every task ends within 30 minutes, so one minute more always reads the final status.
DEFAULT_TIMEOUT = 31 * 60
# solveTask holds the request for up to 80 seconds. Closing it earlier loses the taskId.
SOLVE_TASK_REQUEST_TIMEOUT = 90

# Refused requests that are worth sending again unchanged.
RETRY_CODES = {"RATE_LIMITED", "SERVICE_UNAVAILABLE", "INTERNAL_ERROR"}
MAX_POLL_ATTEMPTS = 5

# Session settings that also apply to requests sent on a connection of their own.
SESSION_SETTINGS = ("headers", "auth", "proxies", "verify", "cert", "trust_env")


class AnySolver:
    def __init__(self, api_key: str, request_timeout: float = 30):
        self.API_KEY = api_key
        self.request_timeout = request_timeout
        self.session = requests.Session()

    def post(
        self, url: str, json: dict, timeout: float | None = None, fresh: bool = False
    ) -> dict[str, Any]:
        """Send a request and return the reply, raising if it is an error.

        `fresh` opens a new connection. An idle one may have been dropped without
        notice, which matters for requests that cannot be sent again.
        """
        send = self._postFresh if fresh else self.session.post
        try:
            res = send(f"{API_BASE}{url}", json=json, timeout=timeout or self.request_timeout)
            data = res.json()
        except requests.RequestException as e:
            raise AnySolverNetworkError(f"{url} request failed: {e}") from e

        # Real API replies always have an errorId, a proxy's or a 404's do not.
        if not isinstance(data, dict) or "errorId" not in data:
            raise AnySolverNetworkError(f"{url} returned an unexpected reply (HTTP {res.status_code})")

        if data["errorId"] != 0 or data.get("status") == "failed":
            error = AnySolverInternalError if data["errorId"] == 2 else AnySolverExternalError
            raise error(
                f"{data.get('errorCode')}: {data.get('errorDescription')}",
                code=data.get("errorCode"),
                description=data.get("errorDescription"),
                task_id=data.get("taskId"),
                cost=data.get("cost"),
                result=data,
            )

        return data

    def createTask(self, task: dict, settings: dict | None = None) -> str:
        """Create a task and return its ID.

        Never resent automatically: a request that got no reply may still have
        created a task, and sending it again could charge you twice.
        """
        return self.post("/createTask", json=self._taskBody(task, settings), fresh=True)["taskId"]

    def getTaskResult(self, taskId: str) -> dict[str, Any]:
        """Read a task's current state once. Raises if the task failed."""
        return self.post("/getTaskResult", json={"clientKey": self.API_KEY, "taskId": taskId})

    def getBalance(self) -> float:
        """Return the balance in USD."""
        return self.post("/getBalance", json={"clientKey": self.API_KEY})["balance"]

    def health(self) -> bool:
        """Return whether the API can be reached and is accepting tasks."""
        try:
            res = self.session.get(f"{API_BASE}/health", timeout=self.request_timeout)
        except requests.RequestException:
            return False
        return res.status_code == 200

    def waitForResult(
        self, taskId: str, timeout: float = DEFAULT_TIMEOUT, delay: float = 5
    ) -> dict[str, Any]:
        """Poll a task until it is ready and return the whole result.

        Temporary errors are retried with backoff. The task is always checked
        once more when `timeout` runs out, so this can overrun by one request.
        """
        self._checkWait(timeout, delay)
        deadline = time.monotonic() + timeout
        failures = 0

        while True:
            wait = delay
            try:
                result = self.getTaskResult(taskId)
            except AnySolverError as e:
                failures += 1
                if not self._isTemporary(e) or failures == MAX_POLL_ATTEMPTS:
                    e.task_id = taskId
                    raise
                wait = 2 ** (failures - 1) + random.random()
            else:
                failures = 0
                if result.get("status") == "ready":
                    return result

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AnySolverTimeoutError(f"Task {taskId} timed out", task_id=taskId)
            time.sleep(min(wait, remaining))

    def solveTask(
        self,
        task: dict,
        settings: dict | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        delay: float = 5,
    ) -> dict[str, Any]:
        """Create a task and wait for it in one request, returning the whole result.

        The API holds the request for up to 80 seconds, whatever `timeout` is.
        A task that is still running after that is polled like in `solve`.
        """
        self._checkWait(timeout, delay)
        deadline = time.monotonic() + timeout
        result = self.post(
            "/solveTask",
            json=self._taskBody(task, settings),
            timeout=max(self.request_timeout, SOLVE_TASK_REQUEST_TIMEOUT),
            fresh=True,
        )
        if result.get("status") == "ready":
            return result
        return self.waitForResult(result["taskId"], max(0, deadline - time.monotonic()), delay)

    def solveFull(
        self,
        task: dict,
        settings: dict | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        delay: float = 5,
    ) -> dict[str, Any]:
        """Like `solve`, but return the whole result, with `cost` and `provider`."""
        # Checked before the task is created, so a bad value never costs anything.
        self._checkWait(timeout, delay)
        return self.waitForResult(self.createTask(task, settings), timeout, delay)

    def solve(
        self,
        task: dict,
        settings: dict | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        delay: float = 5,
    ) -> dict[str, Any]:
        """Create a task, wait for it and return its solution."""
        return self.solveFull(task, settings, timeout, delay)["solution"]

    def _postFresh(self, url: str, **kwargs: Any) -> requests.Response:
        with requests.Session() as session:
            for name in SESSION_SETTINGS:
                setattr(session, name, getattr(self.session, name))
            return session.post(url, **kwargs)

    def _taskBody(self, task: dict, settings: dict | None) -> dict[str, Any]:
        data = {"clientKey": self.API_KEY, "task": task}
        if settings:
            data["settings"] = settings
        return data

    @staticmethod
    def _checkWait(timeout: float, delay: float) -> None:
        if timeout < 0:
            raise ValueError("timeout cannot be negative")
        if delay <= 0:
            raise ValueError("delay must be greater than 0")

    @staticmethod
    def _isTemporary(error: AnySolverError) -> bool:
        if isinstance(error, AnySolverNetworkError):
            return True
        # With a taskId, the task itself failed and polling again cannot help.
        return error.task_id is None and error.code in RETRY_CODES
