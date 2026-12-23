from typing import Any

import requests


class AnySolverError(Exception):
    """Base class for every error this package raises for an API call.

    Branch on `code`, the API's `errorCode`. `task_id` is set whenever a task
    exists, and `cost` is what a failed task was charged (0 if refunded).
    `result` is the API's whole reply, if it was valid. For a failed task it
    can hold `provider`, `usedProxy` and `retry`.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        description: str | None = None,
        task_id: str | None = None,
        cost: float | None = None,
        result: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.description = description
        self.task_id = task_id
        self.cost = cost
        self.result = result


class AnySolverExternalError(AnySolverError):
    """The API returned an error with `errorId` 1."""


class AnySolverInternalError(AnySolverError):
    """The API returned an error with `errorId` 2.

    This does not mean AnySolver is at fault: `VALIDATION_ERROR` is one of them.
    """


class AnySolverTimeoutError(AnySolverError):
    """The task was still running when `timeout` ran out.

    The task keeps running and is charged if it succeeds. Pass `task_id` to
    `waitForResult` to collect it, at most 5 minutes after the task finishes:
    the API deletes it then.
    """


class AnySolverNetworkError(AnySolverError, requests.RequestException):
    """The API could not be reached, or its reply was not a valid API response."""
