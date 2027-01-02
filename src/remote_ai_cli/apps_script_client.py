"""AppsScriptClient (S3): the AI-server side of the Apps Script Web App API.

One POST per request (S3-1):
- redirect followed (Apps Script 302s POST -> GET on the redirect target)
- timeout + bounded retries with exponential backoff (network/5xx only;
  4xx and application-level errors are not retried)
- one request in flight at a time (a lock guards send(); the agent loop is
  single-threaded for transport calls by design)
- token in the JSON body only — never in the URL, never logged
- payload capped (S3-2): events are flushed in bounded batches
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0
MAX_RETRIES = 3
BACKOFF_BASE = 1.0
MAX_BODY_BYTES = 900_000  # stay well under Apps Script's request limits


class AppsScriptError(Exception):
    """Transport-level failure (network, HTTP status, app-level error)."""


class AppsScriptClient:
    def __init__(
        self,
        url: str,
        token: str,
        host_id: str,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = MAX_RETRIES,
    ) -> None:
        if not url:
            raise ValueError("apps_script url is empty")
        if not token:
            raise ValueError("apps_script token is empty")
        self._url = url
        self._token = token
        self._host_id = host_id
        self._timeout = timeout
        self._max_retries = max(1, max_retries)
        self._send_lock = threading.Lock()
        self._session = requests.Session()

    # --- public API -----------------------------------------------------------

    def sync(
        self,
        events: list[dict[str, Any]] | None = None,
        command_updates: list[dict[str, Any]] | None = None,
        sessions: list[dict[str, Any]] | None = None,
        approvals: list[dict[str, Any]] | None = None,
        heartbeat: bool = False,
        purge_before: str = "",
        projects: list[dict[str, str]] | None = None,
        limits: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Push state, pull pending commands + approval decisions.

        Returns the parsed response: {"success": True, "commands": [...],
        "server_time": ...}.
        Raises AppsScriptError on transport failure or app-level error.
        """
        body: dict[str, Any] = {
            "token": self._token,
            "action": "sync",
            "host_id": self._host_id,
        }
        if events:
            body["events"] = events
        if command_updates:
            body["command_updates"] = command_updates
        if sessions:
            body["sessions"] = sessions
        if approvals:
            body["approvals"] = approvals
        if heartbeat:
            body["heartbeat"] = True
        if purge_before:
            body["purge_before"] = purge_before
        if projects is not None:  # an empty list clears the sheet's list
            body["projects"] = projects
        if limits:
            body["limits"] = limits
        return self._post(body)

    def claim(self, command_id: str) -> dict[str, Any] | None:
        """Atomically claim one pending command. Returns the command or None."""
        result = self._post(
            {
                "token": self._token,
                "action": "claim",
                "host_id": self._host_id,
                "command_id": command_id,
            }
        )
        return result.get("command")

    def setup_layout(self) -> None:
        """Create or repair the spreadsheet layout (safe to repeat)."""
        self._post({"token": self._token, "action": "setup", "host_id": self._host_id})

    def health_check(self) -> bool:
        """True when the Web App answers a sync with a valid envelope."""
        try:
            result = self.sync(heartbeat=True)
            return bool(result.get("success"))
        except AppsScriptError as exc:
            logger.warning("Web App health check failed: %s", exc)
            return False

    # --- internals ---------------------------------------------------------------

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if len(payload) > MAX_BODY_BYTES:
            raise AppsScriptError(
                f"payload too large ({len(payload)} bytes > {MAX_BODY_BYTES}); "
                "flush events in smaller batches"
            )
        headers = {"Content-Type": "application/json; charset=UTF-8"}
        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            data: dict[str, Any] | None = None
            retryable = False
            try:
                with self._send_lock:
                    resp = self._session.post(
                        self._url,
                        data=payload,
                        headers=headers,
                        timeout=self._timeout,
                        allow_redirects=True,
                    )
                if resp.status_code >= 500:
                    retryable = True
                    last_error = AppsScriptError(f"HTTP {resp.status_code}")
                elif resp.status_code >= 400:
                    # 4xx: retrying will not help (bad token, bad request).
                    raise AppsScriptError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                else:
                    data = resp.json()
                    if not isinstance(data, dict):
                        raise AppsScriptError(f"unexpected response type: {type(data).__name__}")
                    if not data.get("success"):
                        # Application-level error (unknown action, busy, ...): no retry.
                        raise AppsScriptError(f"app error: {data.get('error', 'unknown')}")
            except (requests.RequestException, ValueError, TimeoutError, OSError) as exc:
                # TimeoutError/OSError cover connection drops the session
                # layer may surface directly (test fakes, socket resets).
                retryable = True
                last_error = exc
            if data is not None:
                return data
            if not retryable or attempt >= self._max_retries - 1:
                raise AppsScriptError(f"request failed: {last_error}") from last_error
            delay = BACKOFF_BASE * (2**attempt)
            logger.warning(
                "Apps Script request failed (%s); retry %d/%d in %.1fs",
                last_error,
                attempt + 1,
                self._max_retries - 1,
                delay,
            )
            time.sleep(delay)
        raise AppsScriptError(f"unreachable: {last_error}")
