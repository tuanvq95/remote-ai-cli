"""SheetsClient: authenticated read/batch-write against Google Sheets v4.

Handles retry with exponential backoff for transient (429/5xx/network) errors.
Never retries auth (401/403) errors — those are configuration problems.
"""

from __future__ import annotations

import logging
from typing import Any

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import Resource, build  # type: ignore[import-untyped]
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, HttpError):
        return exc.resp.status in (429, 500, 502, 503, 504)
    if isinstance(exc, (OSError, TimeoutError)):
        return True
    # google-api client raises httplib2 errors that aren't HttpError
    return "socket timeout" in str(exc).lower() or "connection" in str(exc).lower()


class SheetsClient:
    """Thin wrapper around the Sheets v4 API for the agent's needs."""

    def __init__(self, spreadsheet_id: str, credentials_path: str) -> None:
        self.spreadsheet_id = spreadsheet_id
        creds: Credentials = Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
            credentials_path, scopes=SCOPES
        )
        self._api: Resource = build("sheets", "v4", credentials=creds, cache_discovery=False)

    # --- read ---------------------------------------------------------------

    @retry(
        retry=retry_if_exception(_is_retryable),
        wait=wait_exponential_jitter(initial=1, max=30),
        stop=stop_after_attempt(5),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def read_range(self, sheet: str, cell_range: str) -> list[list[str]]:
        """Read a range, e.g. 'COMMANDS!A2:K100'. Returns rows of strings."""
        result: dict[str, Any] = (
            self._api.spreadsheets()
            .values()
            .get(spreadsheetId=self.spreadsheet_id, range=f"{sheet}!{cell_range}")
            .execute()
        )
        values: list[list[str]] = result.get("values", [])
        return values

    def read_sheet(self, sheet: str) -> list[list[str]]:
        """Read all rows of a sheet (assumes moderate size)."""
        return self.read_range(sheet, "A:Z")

    # --- write ---------------------------------------------------------------

    @retry(
        retry=retry_if_exception(_is_retryable),
        wait=wait_exponential_jitter(initial=1, max=30),
        stop=stop_after_attempt(5),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def append_rows(
        self, sheet: str, rows: list[list[Any]], value_input_option: str = "RAW"
    ) -> None:
        """Append rows at the end of a sheet. Use batches, never per-chunk."""
        if not rows:
            return
        body = {"values": rows}
        (
            self._api.spreadsheets()
            .values()
            .append(
                spreadsheetId=self.spreadsheet_id,
                range=f"{sheet}!A:Z",
                valueInputOption=value_input_option,
                insertDataOption="INSERT_ROWS",
                body=body,
            )
            .execute()
        )

    @retry(
        retry=retry_if_exception(_is_retryable),
        wait=wait_exponential_jitter(initial=1, max=30),
        stop=stop_after_attempt(5),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def batch_update(
        self,
        data: list[dict[str, Any]],
        value_input_option: str = "RAW",
    ) -> None:
        """Batch update (atomic-ish): mixed update/append requests in one call.

        data: list of {"range": "COMMANDS!A5:K5", "values": [[...]]}
        """
        if not data:
            return
        body = {"valueInputOption": value_input_option, "data": data}
        self._api.spreadsheets().values().batchUpdate(
            spreadsheetId=self.spreadsheet_id, body=body
        ).execute()

    # --- health ---------------------------------------------------------------

    def health_check(self) -> bool:
        """Cheap read to verify connectivity + credentials. Returns True on success."""
        try:
            self.read_range("CONFIG", "A1:B1")
            return True
        except Exception as exc:
            logger.warning("Sheets health check failed: %s", exc)
            return False
