"""The project list in config.yaml, edited as text: a YAML dump would lose the
comments. Used by setup.cmd and by the manager window."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from typing import Any

import yaml

from remote_ai_cli.paths import path_under_root


class SetupError(Exception):
    """Something the user has to fix by hand."""


def load_agent_section(config_file: Path) -> dict[str, Any]:
    return dict(yaml.safe_load(config_file.read_bytes())["agent"])


def folder_problem(folder: str, projects: list[dict[str, Any]], roots: list[str]) -> str:
    """Why this folder cannot be added, or ""."""
    if not folder:
        return "Chưa chọn thư mục."
    path = Path(folder)
    if not path.is_absolute() or not path.is_dir():
        return f"Không tìm thấy thư mục {folder}"
    if path == Path(path.anchor) or path == Path.home():
        return "Không dùng cả ổ đĩa hoặc thư mục người dùng. Hãy chọn đúng thư mục dự án."
    if any(same_folder(folder, str(p["working_dir"])) for p in projects):
        return "Thư mục này đã có trong danh sách."
    if roots and not any(path_under_root(folder, r) for r in roots):
        return f"Thư mục nằm ngoài project_root_dirs trong config.yaml: {', '.join(roots)}"
    return ""


def same_folder(a: str, b: str) -> bool:
    return path_under_root(a, b) and path_under_root(b, a)


def new_project(folder: str, projects: list[dict[str, Any]]) -> dict[str, str]:
    path = os.path.normpath(folder)
    name = os.path.basename(path)
    project_id = _project_id(name, {str(p["project_id"]) for p in projects})
    return {"project_id": project_id, "name": name, "working_dir": path}


def _project_id(name: str, taken: set[str]) -> str:
    """Letters without accents, digits, "-" and "_": what config.py accepts."""
    plain = unicodedata.normalize("NFD", name.replace("đ", "d").replace("Đ", "D"))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    base = re.sub(r"[^A-Za-z0-9_]+", "-", plain).strip("-") or "du-an"
    project_id, number = base, 2
    while project_id in taken:
        project_id, number = f"{base}-{number}", number + 1
    return project_id


def add_projects(config_file: Path, added: list[dict[str, str]]) -> None:
    """Insert at the top of the list."""
    lines, newline, wanted = _read(config_file)
    wanted["agent"]["projects"] = added + list(wanted["agent"].get("projects") or [])
    start = _list_line(lines)
    if start is not None:
        following = next((n for n in lines[start + 1 :] if n.strip() and n.strip()[0] != "#"), "")
        item = re.match(r"( *)- ", following)
        indent = item.group(1) if item else "    "
        block = ["  projects:"]
        for project in added:
            fields = [f"{key}: {_quoted(value)}" for key, value in project.items()]
            block += [f"{indent}- {fields[0]}", *(f"{indent}  {field}" for field in fields[1:])]
        text = newline.join([*lines[:start], *block, *lines[start + 1 :]])
        if _parses_to(text, wanted):
            replace_file(config_file, text.encode("utf-8"))
            return
    raise SetupError(
        "Không tự thêm được dự án vào config.yaml. Mở file đó và thêm vào mục "
        "agent > projects theo mẫu có sẵn."
    )


def remove_project(config_file: Path, project_id: str) -> None:
    lines, newline, wanted = _read(config_file)
    projects = list(wanted["agent"].get("projects") or [])
    # Every one with this id: one left behind would still be allowed.
    gone = [i for i, p in enumerate(projects) if str(p["project_id"]) == project_id]
    if not gone:
        return
    left = [p for i, p in enumerate(projects) if i not in gone]
    wanted["agent"]["projects"] = left
    start = _list_line(lines)
    spans = [_item_span(lines, start + 1, i) for i in gone] if start is not None else [None]
    if start is not None and None not in spans:
        kept = list(lines)
        for span in reversed(spans):
            assert span is not None
            del kept[span[0] : span[1]]
        if not left:
            kept[start] = "  projects: []"
        text = newline.join(kept)
        if _parses_to(text, wanted):
            replace_file(config_file, text.encode("utf-8"))
            return
    raise SetupError(
        f"Không tự bỏ được {project_id} khỏi config.yaml. Mở file đó và xóa dự án này "
        "trong mục agent > projects."
    )


def _read(config_file: Path) -> tuple[list[str], str, dict[str, Any]]:
    raw = config_file.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    return raw.split(newline), newline, yaml.safe_load(raw)


def _list_line(lines: list[str]) -> int | None:
    pattern = re.compile(r"  projects:\s*(\[\s*\])?\s*(#.*)?")
    return next((i for i, line in enumerate(lines) if pattern.fullmatch(line)), None)


def _item_span(lines: list[str], first: int, index: int) -> tuple[int, int] | None:
    """Lines [start, end) of one list item."""
    indent: int | None = None
    for i in range(first, len(lines)):
        item = re.match(r"( *)- ", lines[i])
        if item is None or (indent is not None and len(item.group(1)) != indent):
            continue
        indent = len(item.group(1))
        if index:
            index -= 1
            continue
        end = i + 1
        while end < len(lines) and lines[end].startswith(" " * (indent + 1)):
            end += 1
        return i, end
    return None


def _quoted(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _parses_to(text: str, wanted: Any) -> bool:
    try:
        return bool(yaml.safe_load(text) == wanted)
    except yaml.YAMLError:
        return False


def replace_file(path: Path, content: bytes) -> None:
    """All or nothing, so an interruption never leaves half a file."""
    temporary = path.with_name(path.name + ".new")
    temporary.write_bytes(content)
    os.replace(temporary, path)
