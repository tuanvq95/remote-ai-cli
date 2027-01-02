"""Tests for the questions asked by setup.cmd (setup_wizard)."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from remote_ai_cli import setup_wizard as wizard
from remote_ai_cli.apps_script_client import AppsScriptError
from remote_ai_cli.project_list import SetupError

ROOT = Path(__file__).resolve().parents[1]
URL = "https://script.google.com/macros/s/AKfy_cb-1/exec"


class Answers:
    """Answers the questions in order; a question too many fails the test."""

    def __init__(self, *lines: str, secrets: tuple[str, ...] = (), folders: Any = ()) -> None:
        self.lines, self.secrets, self.folders = list(lines), list(secrets), list(folders)
        self.checked: list[tuple[str, str]] = []
        self.problems: list[str] = []  # of each connection check; "" or none left = it works

    def ui(self) -> wizard.Ui:
        def check(url: str, token: str) -> str:
            self.checked.append((url, token))
            return self.problems.pop(0) if self.problems else ""

        return wizard.Ui(
            ask=lambda _: self.lines.pop(0),
            ask_secret=lambda _: self.secrets.pop(0),
            pick_folder=lambda: self.folders.pop(0),
            check=check,
        )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name in ("config.yaml", ".env.example"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    # On an AI Server that is set up, config.yaml already lists its real projects.
    config = tmp_path / "config.yaml"
    text = config.read_bytes().decode("utf-8")
    text = re.sub(r"(?m)^  projects:.*?(\r?\n)(?:    .*\n)*", r"  projects: []\1", text)
    config.write_bytes(text.encode("utf-8"))
    return tmp_path


@pytest.fixture
def folder(tmp_path: Path) -> Callable[[str], str]:
    def make(name: str) -> str:
        path = tmp_path / "work" / name
        path.mkdir(parents=True)
        return str(path)

    return make


def projects(root: Path) -> list[dict[str, str]]:
    config = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    return list(config["agent"]["projects"] or [])


# --- connection -----------------------------------------------------------------


def test_first_setup_writes_the_connection(root: Path) -> None:
    answers = Answers(f'  "{URL}" ', secrets=(" tok-1 ",))
    wizard.setup_connection(root, answers.ui())
    env = (root / ".env").read_text(encoding="utf-8")
    assert f"RAI_WEBAPP_URL={URL}\n" in env and "RAI_AGENT_TOKEN=tok-1\n" in env
    assert "YOUR_DEPLOYMENT_ID" not in env and "paste-token-here" not in env
    assert answers.checked == [(URL, "tok-1")]


def test_working_connection_is_kept_without_questions(root: Path) -> None:
    before = f"# mine\nRAI_WEBAPP_URL={URL}\nRAI_AGENT_TOKEN=tok\nOTHER=1\n"
    (root / ".env").write_text(before, encoding="utf-8")
    wizard.setup_connection(root, Answers().ui())
    assert (root / ".env").read_text(encoding="utf-8") == before


def test_broken_connection_asks_again_and_keeps_other_lines(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (root / ".env").write_text(
        f"RAI_WEBAPP_URL={URL}\nRAI_AGENT_TOKEN=old-secret\nOTHER=1\n", encoding="utf-8"
    )
    answers = Answers("", "", secrets=("bad-secret", "new-secret"))  # Enter keeps the link
    answers.problems = ["Sai mã", "Sai mã"]
    wizard.setup_connection(root, answers.ui())
    env = (root / ".env").read_text(encoding="utf-8")
    assert env == f"RAI_WEBAPP_URL={URL}\nRAI_AGENT_TOKEN=new-secret\nOTHER=1\n"
    shown = capsys.readouterr().out
    assert "Sai mã" in shown and "secret" not in shown


@pytest.mark.parametrize(
    "bad",
    ["", "abc", "http://script.google.com/macros/s/x/exec", URL.replace("exec", "dev"), URL + "?a"],
)
def test_wrong_link_is_asked_again(root: Path, bad: str) -> None:
    answers = Answers(bad, URL, secrets=("tok",))
    wizard.setup_connection(root, answers.ui())
    assert answers.checked == [(URL, "tok")]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("app error: unauthorized", "AGENT_TOKEN"),
        ("app error: spreadsheet not configured: run setupRai in the editor", "setupRai"),
        ("request failed: Expecting value: line 1 column 1 (char 0)", "Anyone"),
        ("HTTP 404: gone", "Anyone"),
        ("request failed: connection refused", "mạng"),
    ],
)
def test_problem_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch, error: str, expected: str
) -> None:
    def fail(self: Any, **_: Any) -> None:
        raise AppsScriptError(error)

    monkeypatch.setattr("remote_ai_cli.setup_wizard.AppsScriptClient.sync", fail)
    assert expected in wizard.check_connection(URL, "tok")


# --- projects -------------------------------------------------------------------


def test_first_project_keeps_the_rest_of_the_file(root: Path, folder: Callable[[str], str]) -> None:
    before = (root / "config.yaml").read_text(encoding="utf-8")
    path = folder("Bán hàng Đà Nẵng's")
    wizard.setup_projects(root, Answers("n", folders=[path]).ui())
    assert projects(root) == [
        {"project_id": "Ban-hang-Da-Nang-s", "name": "Bán hàng Đà Nẵng's", "working_dir": path}
    ]
    after = (root / "config.yaml").read_text(encoding="utf-8")
    assert [line for line in before.splitlines() if line not in after.splitlines()] == [
        "  projects: []"
    ]


def test_second_run_adds_and_never_repeats(root: Path, folder: Callable[[str], str]) -> None:
    first, second = folder("a/api"), folder("b/api")
    wizard.setup_projects(root, Answers("n", folders=[first]).ui())
    wizard.setup_projects(root, Answers("y", "y", "n", folders=[first, second]).ui())
    assert [(p["project_id"], p["working_dir"]) for p in projects(root)] == [
        ("api-2", second),
        ("api", first),
    ]
    unchanged = (root / "config.yaml").read_bytes()
    wizard.setup_projects(root, Answers("").ui())
    assert (root / "config.yaml").read_bytes() == unchanged


def test_list_written_by_hand_is_extended(root: Path, folder: Callable[[str], str]) -> None:
    config = root / "config.yaml"
    by_hand = "  projects:\n  - project_id: old\n    working_dir: D:\\old"
    text = config.read_text(encoding="utf-8").replace("  projects: []", by_hand)
    config.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    wizard.setup_projects(root, Answers("y", "n", folders=[folder("new")]).ui())
    assert [p["project_id"] for p in projects(root)] == ["new", "old"]
    assert b"\n" not in config.read_bytes().replace(b"\r\n", b"")


def test_a_list_it_cannot_edit_is_left_alone(root: Path, folder: Callable[[str], str]) -> None:
    config = root / "config.yaml"
    text = config.read_text(encoding="utf-8")
    inline = "  projects: [{project_id: old, working_dir: 'D:\\old'}]"
    config.write_text(text.replace("  projects: []", inline), encoding="utf-8")
    before = config.read_bytes()
    with pytest.raises(SetupError, match=r"config\.yaml"):
        wizard.setup_projects(root, Answers("y", "n", folders=[folder("new")]).ui())
    assert config.read_bytes() == before


def test_drive_and_home_are_refused(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = str(root)
    monkeypatch.setattr(Path, "home", lambda: Path(home))
    drive = Path(home).anchor
    wizard.setup_projects(root, Answers("y", "n", folders=[drive, home]).ui())
    assert projects(root) == []


def test_closing_the_dialog_adds_nothing(root: Path) -> None:
    before = (root / "config.yaml").read_bytes()
    wizard.setup_projects(root, Answers("n", folders=[""]).ui())
    assert (root / "config.yaml").read_bytes() == before


# --- the whole run ----------------------------------------------------------------


def test_result_is_a_valid_configuration(
    root: Path, folder: Callable[[str], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_ai_cli import config

    monkeypatch.setattr(config, "PROJECT_ROOT", root)
    for name in ("RAI_WEBAPP_URL", "RAI_AGENT_TOKEN"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    path = folder("shop")
    answers = Answers(URL, "n", secrets=("tok",), folders=[path])
    assert wizard.run(root, answers.ui()) == 0
    cfg = config.load_config()
    assert (cfg.apps_script.url, cfg.agent.projects[0].working_dir) == (URL, path)


def test_stopping_half_way_is_not_a_success(root: Path) -> None:
    def stop(_: str) -> str:
        raise KeyboardInterrupt

    ui = Answers().ui()
    ui.ask = stop
    assert wizard.run(root, ui) == 1
    assert not (root / ".env").exists()
