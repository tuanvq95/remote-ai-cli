"""The questions of setup.cmd: the Web App connection and the projects.

Run by scripts/install.ps1 once the virtualenv exists. Safe to repeat: what
works already is kept, and config.yaml keeps its comments.
"""

from __future__ import annotations

import getpass
import io
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from remote_ai_cli.apps_script_client import AppsScriptClient, AppsScriptError
from remote_ai_cli.config import PROJECT_ROOT
from remote_ai_cli.project_list import (
    SetupError,
    add_projects,
    folder_problem,
    load_agent_section,
    new_project,
    replace_file,
)
from remote_ai_cli.providers.claude_provider import find_claude_exe
from remote_ai_cli.providers.codex_provider import find_codex_exe

URL_KEY = "RAI_WEBAPP_URL"
TOKEN_KEY = "RAI_AGENT_TOKEN"
URL_PATTERN = re.compile(r"https://script\.google\.com/(a/)?macros/([^/?#\s]+/)?s/[\w-]+/exec")
PLACEHOLDERS = ("YOUR_DEPLOYMENT_ID", "paste-token-here")


@dataclass
class Ui:
    ask: Callable[[str], str]
    ask_secret: Callable[[str], str]
    pick_folder: Callable[[], str]
    # What is wrong with a connection, or "".
    check: Callable[[str, str], str]


# --- connection -----------------------------------------------------------------


def check_connection(url: str, token: str) -> str:
    """Reads the queue only: the AI Server does not show up as online yet."""
    try:
        AppsScriptClient(url, token, host_id="setup", max_retries=1).sync()
    except AppsScriptError as exc:
        error = str(exc)
        if "unauthorized" in error:
            return (
                "Sai mã. Lấy AGENT_TOKEN (không phải CLIENT_TOKEN) trong Apps Script: "
                "Project Settings > Script properties."
            )
        if "not configured" in error:
            return "Google Sheet chưa sẵn sàng. Chạy hàm setupRai trong Apps Script rồi thử lại."
        if "Expecting value" in error or "HTTP 4" in error:
            return (
                "Link không trả lời đúng. Kiểm tra link Web App và mục "
                "Who has access của bản deploy phải là Anyone."
            )
        return f"Không kết nối được, kiểm tra mạng rồi thử lại ({error})."
    return ""


def setup_connection(root: Path, ui: Ui) -> None:
    env_file = root / ".env"
    saved = dotenv_values(env_file) if env_file.exists() else {}
    url, token = (_real(saved.get(key)) for key in (URL_KEY, TOKEN_KEY))
    if url and token:
        problem = ui.check(url, token)
        if not problem:
            print("Kết nối Web App: tốt, giữ nguyên.")
            return
        print(problem)
    while True:
        url = _ask_url(ui, url)
        token = ui.ask_secret("Mã AGENT_TOKEN (không hiện khi dán, Enter để xong): ").strip()
        if not token:
            continue
        problem = ui.check(url, token)
        if not problem:
            break
        print(problem)
    _save_env(root, {URL_KEY: url, TOKEN_KEY: token})
    print("Kết nối Web App: tốt, đã lưu vào .env.")


def _real(value: str | None) -> str:
    return "" if not value or any(p in value for p in PLACEHOLDERS) else value


def _ask_url(ui: Ui, current: str) -> str:
    hint = " (Enter để giữ link cũ)" if current else ""
    while True:
        url = ui.ask(f"Link Web App, kết thúc bằng /exec{hint}: ").strip().strip("\"'")
        if not url and current:
            return current
        if URL_PATTERN.fullmatch(url):
            return url
        print("Link phải có dạng https://script.google.com/macros/s/.../exec")


def _save_env(root: Path, values: dict[str, str]) -> None:
    env_file = root / ".env"
    source = env_file if env_file.exists() else root / ".env.example"
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    for key, value in values.items():
        new = f"{key}={value}"
        if any(line.startswith(f"{key}=") for line in lines):
            lines = [new if line.startswith(f"{key}=") else line for line in lines]
        else:
            lines.append(new)
    replace_file(env_file, ("\n".join(lines) + "\n").encode("utf-8"))


# --- projects -------------------------------------------------------------------


def setup_projects(root: Path, ui: Ui) -> None:
    config_file = root / "config.yaml"
    agent = load_agent_section(config_file)
    known: list[dict[str, Any]] = list(agent.get("projects") or [])
    roots: list[str] = list(agent.get("project_root_dirs") or [])
    for project in known:
        print(f"Dự án đang có: {project['project_id']} ({project['working_dir']})")
    if known and not _yes(ui.ask("Thêm dự án? (y/N): ")):
        return

    added: list[dict[str, str]] = []
    while True:
        print("Chọn thư mục dự án mà AI được phép làm việc...")
        folder = ui.pick_folder()
        problem = folder_problem(folder, known + added, roots)
        if problem:
            print(problem)
        else:
            project = new_project(folder, known + added)
            added.append(project)
            print(f"Đã thêm: {project['project_id']} ({project['working_dir']})")
        if not _yes(ui.ask("Chọn thêm thư mục khác? (y/N): ")):
            break
    if added:
        add_projects(config_file, added)
    elif not known:
        print("Chưa có dự án nào. Chạy lại setup.cmd khi muốn thêm.")


def _yes(answer: str) -> bool:
    return answer.strip().lower() in ("y", "yes", "c", "có", "co")


# --- the whole run ----------------------------------------------------------------


def show_clis() -> None:
    found = False
    for name, find, package in (
        ("Claude Code", find_claude_exe, "@anthropic-ai/claude-code"),
        ("Codex", find_codex_exe, "@openai/codex"),
    ):
        try:
            find()
        except FileNotFoundError:
            print(f"{name}: chưa cài. Nếu cần: npm install -g {package}")
        else:
            found = True
            print(f"{name}: đã cài.")
    if not found:
        print("Cần ít nhất một trong hai. Cài và đăng nhập xong thì chạy lại setup.cmd.")


def run(root: Path, ui: Ui) -> int:
    try:
        setup_connection(root, ui)
        setup_projects(root, ui)
    except SetupError as exc:
        print(exc)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nĐã dừng cài đặt.")
        return 1
    show_clis()
    return 0


def _pick_folder() -> str:
    try:
        import tkinter
        from tkinter import filedialog

        window = tkinter.Tk()
        window.withdraw()
        window.attributes("-topmost", True)  # else it opens behind the console
        try:
            return str(filedialog.askdirectory(parent=window, title="Chọn thư mục dự án") or "")
        finally:
            window.destroy()
    except Exception:  # a Python without tkinter
        return input("Dán đường dẫn thư mục dự án: ").strip().strip('"')


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")
    ui = Ui(ask=input, ask_secret=getpass.getpass, pick_folder=_pick_folder, check=check_connection)
    raise SystemExit(run(PROJECT_ROOT, ui))


if __name__ == "__main__":
    main()
