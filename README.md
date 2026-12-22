# Python Wrapper for AnySolver

Unofficial API wrapper for the [AnySolver](https://anysolver.com/) service.

## Requirements
- Python 3.10+

## Installation
```
pip install anysolver-api
```

or

```
uv add anysolver-api
```

## Usage
```py
from anysolver_api import AnySolver

solver = AnySolver("API_KEY")

balance = solver.getBalance()
print(f"Balance: ${balance}")

result = solver.solve(
    {
        "type": "TaskType",
        "websiteKey": "KEY",
        "websiteURL": "https://someurl.com/"
    }
)['token']
```
For extra fields, use the documentation for the specific task on the AnySolver API.

You can also provide extra settings, e.g. for routing through specific models / auto route settings:
```py
result = solver.solve(
    task = {
        "type": "TaskType",
        "websiteKey": "KEY",
        "websiteURL": "https://someurl.com/"
    },
    settings = {
        "routing": { "mode": "autoCheapest" }
    },
    timeout = 120, # how long to wait for solution, 3 minutes by default
    delay = 5 # time between checks
)['token']
```

A task can run for up to 30 minutes. One you stop waiting for keeps running and is still charged if it succeeds, so catch `AnySolverTimeoutError` to pick it up again (see [Error handling](#error-handling)), or pass `timeout = 31 * 60` to always wait for the final result.

### Other calls
```py
# Create and wait in one request, with no polling delay. Returns the whole result.
result = solver.solveTask({...})
print(result["solution"], result["cost"], result["provider"])

# Same as solve(), but returns the whole result instead of just the solution.
result = solver.solveFull({...})

# Create a task now and collect it later, within 5 minutes of it finishing.
task_id = solver.createTask({...})
result = solver.waitForResult(task_id)

# True if the API is up and accepting tasks.
solver.health()
```

AnySolver deletes a task 5 minutes after it finishes. Collecting it later raises `TASK_NOT_FOUND`, and the solution is lost even though you paid for it.

### Proxies
With a single proxy, a new API key also needs `allowProxyReuse`, otherwise the request is refused:
```py
result = solver.solve(
    {
        "type": "ReCaptchaV2Token",
        "websiteKey": "KEY",
        "websiteURL": "https://someurl.com/",
        "pageTitle": "Title of the page",
        "proxy": "http://user:pass@host:port"
    },
    settings = { "allowProxyReuse": True }
)
```

## Error handling

Every API error is an `AnySolverError`. Check `e.code` to see what went wrong, using the [list of error codes](https://anysolver.com/docs/errors/error-codes):
```py
from anysolver_api import AnySolverError, AnySolverTimeoutError

try:
    result = solver.solve({...})
except AnySolverTimeoutError as e:
    # still running: pick it up again instead of paying for a new task
    result = solver.waitForResult(e.task_id)["solution"]
except AnySolverError as e:
    print(e.code, e.description, e.task_id, e.cost)
```

`e.result` is the API's whole reply, or `None` if there was no valid one. For a failed task it can include `provider`, `usedProxy` (with its `index` in your proxy list) and, with `settings = { "statistics": True }`, every attempt in `retry`. `usedProxy` contains the proxy's password, so be careful when logging it.

| Exception | When |
| --- | --- |
| `AnySolverTimeoutError` | The task was still running when `timeout` ran out |
| `AnySolverNetworkError` | AnySolver could not be reached, or sent an invalid reply. Also a `requests.RequestException` |
| `AnySolverExternalError` | The API returned `errorId` 1 |
| `AnySolverInternalError` | The API returned `errorId` 2. This can still be your input, e.g. `VALIDATION_ERROR` |

Temporary errors while waiting for a task are retried for you. Creating a task is never retried, because a request that got no reply may still have created one and you could be charged twice.

## Development
```
uv run pytest
uv run ruff check
uv run mypy src
```
