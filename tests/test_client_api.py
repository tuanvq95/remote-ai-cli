"""Contract tests for machine B's client: the `view` and `submit` actions."""

from __future__ import annotations

from typing import Any

import pytest

from contract_env import NODE, Env
from remote_ai_cli.providers.base import ProviderEvent, ProviderStatus

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def chat(env: Env, *prompts: str) -> str:
    """A session opened from the sheet, with `prompts` sent to the agent."""
    env.type("/new proj-a claude api", *prompts)
    env.tick()
    return env.open_session()


def texts(view: dict[str, Any]) -> list[str]:
    return [o["content"] for o in view["outputs"]]


# --- view -----------------------------------------------------------------------


def test_view_returns_only_changes(env: Env) -> None:
    sid = chat(env, "xin chao")
    first = env.client_view(sid)
    assert [c["text"] for c in first["commands"]] == ["/new proj-a claude api", "xin chao"]
    assert [s["title"] for s in first["sessions"]] == ["api"]
    assert first["samples"] == [{"name": "/review", "description": "Review code"}]
    again = env.client_view(sid, since=first["rev"])
    assert again["unchanged"] is True and again["rev"] == first["rev"]
    assert "sessions" not in again and again["server_time"]


def test_view_after_reply_has_only_the_new_output(env: Env) -> None:
    sid = chat(env, "viec 1")
    env.claude.finish(sid, "cu")
    env.type("viec 2")
    env.tick()
    before = env.client_view(sid)
    env.claude.finish(sid, "xong")
    env.tick()
    view = env.client_view(sid, since=before["rev"])
    assert texts(view) == ["xong"]
    [command] = view["commands"]
    assert (command["text"], command["status"]) == ("viec 2", "DONE")
    assert view["outputs"][0]["command_id"] == command["command_id"]
    assert view["active"] == []


def test_view_reads_rows_written_before_rev_existed(env: Env) -> None:
    sid = chat(env, "viec")
    env.claude.finish(sid, "xong")
    env.tick()
    env.bridge.call("forgetRev")
    view = env.client_view(sid)
    assert len(view["commands"]) == 2
    assert texts(view)[1:] == ["xong"]  # the first one answers /new
    assert env.client_view(sid, since=view["rev"])["unchanged"] is True
    env.type("moi")
    assert [c["text"] for c in env.client_view(sid, since=view["rev"])["commands"]] == ["moi"]


def test_view_unchanged_does_not_open_the_spreadsheet(env: Env) -> None:
    rev = env.client_view(chat(env))["rev"]
    opened = env.bridge.call("opened")
    env.client_view(since=rev)
    assert env.bridge.call("opened") == opened


def test_view_keeps_other_sessions_out(env: Env) -> None:
    first = chat(env, "cua a")
    second = chat(env, "cua b")
    env.claude.emit(second, ProviderEvent(kind="tool", text="cua b"))
    env.tick()
    view = env.client_view(first)
    assert "cua b" not in texts(view)
    assert "cua b" in texts(env.client_view(second))
    assert {a["session_id"] for a in view["active"]} == {first, second}
    assert [s["session_id"] for s in view["sessions"]] == [first, second]


def test_heartbeat_moves_last_contact_without_new_rev(env: Env) -> None:
    before = env.client_view(chat(env))
    assert before["last_contact"] == ""
    env.core.heartbeat()
    after = env.client_view(since=before["rev"])
    assert after["unchanged"] is True and after["last_contact"]


def test_view_lists_requests_waiting_in_every_session(env: Env) -> None:
    sid = chat(env, "xoa file")
    env.claude.handles[sid].status = ProviderStatus.PENDING_APPROVAL
    request = ProviderEvent(kind="approval_request", text="Bash: rm a.txt", approval_id="7")
    env.claude.emit(sid, request)
    env.tick()
    view = env.client_view("")
    [approval] = view["approvals"]
    assert approval["approval_id"] and approval["session_id"] == sid
    assert "rm a.txt" in approval["detail"]
    env.type("/ok")
    env.tick()
    assert env.client_view("", since=view["rev"])["approvals"] == []


def test_view_notices_a_removed_row(env: Env) -> None:
    sid = chat(env)
    before = env.client_view(sid)
    assert [p["project_id"] for p in before["projects"]] == []
    env.core.mirror_projects()
    env.tick()
    added = env.client_view(sid, since=before["rev"])
    assert [p["project_id"] for p in added["projects"]] == ["proj-a"]
    env.db.execute("UPDATE projects SET allowed = 0")
    env.core.mirror_projects()
    env.tick()
    assert env.client_view(sid, since=added["rev"])["projects"] == []


@pytest.mark.parametrize("since", ["abc", None, -1, 10**9])
def test_unusable_since_returns_everything(env: Env, since: Any) -> None:
    sid = chat(env, "viec")
    assert len(env.client_view(sid, since=since)["commands"]) == 2
