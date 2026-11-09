# Screen Reader refactor

Run with `uvicorn server:app --port 7860 --reload`.

Forced alignment is now opt-in and isolated in a child process:

```bash
ALIGNMENT_ENABLED=1 uvicorn server:app --port 7860
```

Install it with `pip install -e ".[alignment,test]"`. The isolation matters because
MMS_FA can use enough memory for the operating system to SIGKILL the process. A
SIGKILL bypasses Python exceptions and logging; previously it could terminate the
whole server with no application log. Now only the worker dies, the WebSocket gets
an `alignment_error`, and the server remains alive.

Tests: `pytest -q`.
