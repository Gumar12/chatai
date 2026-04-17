"""Тонкая обёртка над gspread для односторонней выгрузки в Google Sheets.

Канонический алгоритм и имена листов — docs/projects/logochat-ai/3-yellow/integrations.md
§«Google Sheets API (через gspread)».
"""
from __future__ import annotations

from threading import Lock
from typing import Any

import gspread
from google.oauth2.service_account import Credentials
from gspread.exceptions import WorksheetNotFound

from app.config import get_settings

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

_spreadsheet: Any | None = None
_lock = Lock()


def is_enabled() -> bool:
    s = get_settings()
    return bool(s.GOOGLE_SHEETS_ENABLED and s.GOOGLE_SHEET_ID and s.GOOGLE_SA_KEY_PATH)


def _build_spreadsheet() -> Any:
    s = get_settings()
    creds = Credentials.from_service_account_file(s.GOOGLE_SA_KEY_PATH, scopes=SCOPES)
    client = gspread.authorize(creds)
    return client.open_by_key(s.GOOGLE_SHEET_ID)


def get_spreadsheet() -> Any:
    """Lazy singleton. gspread-клиент и Spreadsheet переиспользуются между вызовами."""
    global _spreadsheet
    if _spreadsheet is not None:
        return _spreadsheet
    with _lock:
        if _spreadsheet is None:
            _spreadsheet = _build_spreadsheet()
    return _spreadsheet


def reset_spreadsheet_cache() -> None:
    global _spreadsheet
    with _lock:
        _spreadsheet = None


def get_or_create_worksheet(spreadsheet: Any, title: str, headers: list[str]) -> Any:
    """Вернуть лист; создать с заголовками если отсутствует; записать заголовки если пуст."""
    try:
        ws = spreadsheet.worksheet(title)
    except WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=title, rows=1000, cols=max(len(headers), 8))
        ws.append_row(headers, value_input_option="USER_ENTERED")
        return ws

    first = ws.row_values(1)
    if not first:
        ws.append_row(headers, value_input_option="USER_ENTERED")
    return ws


def append_rows_batch(ws: Any, rows: list[list[Any]]) -> None:
    """Батч-append. Пустой список — no-op."""
    if not rows:
        return
    ws.append_rows(rows, value_input_option="USER_ENTERED")
