"""The manager window of the AI Server, opened with manager.cmd.

Only the window: everything it does is in manager.Manager. Slow work runs on a
background thread, and closing the window leaves the agent as it is.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import queue
import threading
import time
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from remote_ai_cli.claude_history import UsageRow
from remote_ai_cli.claude_limits import NOT_READ, Limit, LimitsError
from remote_ai_cli.manager import (
    BUSY,
    BY_DAY,
    BY_PROJECT,
    BY_SESSION,
    EXISTING,
    LIVE,
    OFFLINE,
    RUNNING,
    STARTING,
    STATUS_LABELS,
    STOPPED,
    AgentState,
    Manager,
    ManagerError,
    Project,
    Session,
)
from remote_ai_cli.project_list import SetupError

TITLE = "Quản lý AI Server"
ICON = Path(__file__).with_name("manager.ico")
REFRESH_MS = 3000
LIMITS_SECONDS = 300.0  # each reading starts the Claude CLI
LIMITS_RETRY_SECONDS = 30.0  # after a period ended
STATES = {
    RUNNING: ("#1a7f37", "Đang chạy"),
    STARTING: ("#b36b00", "Đang khởi động"),
    OFFLINE: ("#b36b00", "Mất kết nối với Google Sheet"),
    STOPPED: ("#8a8a8a", "Đã tắt"),
}
PERIODS: dict[str, int | None] = {
    "Hôm nay": 1,
    "7 ngày": 7,
    "30 ngày": 30,
    "Tất cả": None,
}
USAGE_NOTE = (
    "Chỉ tính Claude trên máy này, kể cả ngoài agent, theo dữ liệu Claude còn giữ. "
    "Hạn mức là của cả tài khoản Claude, kể cả trên máy khác."
)
WEEKDAYS = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")


def _when(moment: datetime | None) -> str:
    if moment is None:
        return ""
    local = moment.astimezone()
    days = (datetime.now().date() - local.date()).days
    if days == 0:
        return local.strftime("%H:%M")
    if days == 1:
        return local.strftime("Hôm qua %H:%M")
    return local.strftime("%d/%m/%Y")


def _reset_text(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return "Chưa dùng trong kỳ này"
    minutes = int((moment - now).total_seconds() // 60)
    if minutes < 0:
        return "Vừa reset"
    local = moment.astimezone()
    days = (local.date() - now.astimezone().date()).days
    day = {0: "hôm nay", 1: "ngày mai"}.get(days, f"{WEEKDAYS[local.weekday()]} {local:%d/%m}")
    if minutes >= 24 * 60:
        left = f"{minutes // (24 * 60)} ngày {minutes // 60 % 24} giờ"
    elif minutes >= 60:
        left = f"{minutes // 60} giờ {minutes % 60} phút"
    else:
        left = f"{minutes} phút"
    return f"Reset lúc {local:%H:%M} {day} (còn {left})"


def _number(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def _scaled(widget: tk.Misc, pixels: int) -> int:
    """Pixels at 100% zoom, as pixels of this screen."""
    return round(pixels * widget.winfo_fpixels("1i") / 96)


class Table(ttk.Frame):
    """A list with a scroll bar that keeps its selection when it is filled again."""

    def __init__(self, parent: tk.Misc, columns: list[tuple[str, int, bool]]) -> None:
        super().__init__(parent)
        names = [name for name, _, _ in columns]
        self.tree = ttk.Treeview(self, columns=names, show="headings", selectmode="browse")
        widest = max(width for _, width, _ in columns)
        for name, width, is_number in columns:
            anchor: Any = "e" if is_number else "w"
            self.tree.heading(name, text=name, anchor=anchor)
            self.tree.column(
                name, width=_scaled(self, width), anchor=anchor, stretch=width == widest
            )
        bar = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.empty = ttk.Label(self.tree, style="Empty.TLabel")
        self.tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self._shown: list[tuple[str, tuple[str, ...]]] | None = None

    def fill(self, rows: list[tuple[str, tuple[str, ...]]], empty: str) -> None:
        if rows == self._shown:
            return
        self._shown = rows
        selected, top = self.selected(), self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        for key, values in rows:
            self.tree.insert("", "end", iid=key, values=values)
        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
        self.tree.yview_moveto(top)
        self.empty.configure(text=empty)
        if rows:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.5, anchor="center")

    def selected(self) -> str:
        chosen = self.tree.selection()
        return str(chosen[0]) if chosen else ""


class ManagerWindow:
    def __init__(self, root: tk.Tk, manager: Manager) -> None:
        self.root = root
        self.manager = manager
        self.projects: list[Project] = []
        self.sessions: dict[str, Session] = {}
        self.agent = AgentState(STOPPED)
        self._done: queue.Queue[Callable[[], None]] = queue.Queue()
        self._busy = ""  # what the running action is, or ""
        self._reading = False
        self._read_again = False
        self._timer = ""
        self._closing = False
        self._limits: list[Limit] = []
        self._limits_problem = ""
        self._limits_read_at = float("-inf")
        self._limits_reading = False

        root.title(TITLE)
        with contextlib.suppress(tk.TclError):  # a missing icon is no reason to stop
            root.iconbitmap(default=str(ICON))  # type: ignore[no-untyped-call]
        root.minsize(_scaled(root, 760), _scaled(root, 480))
        root.geometry(f"{_scaled(root, 900)}x{_scaled(root, 560)}")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._style()
        self._build_header()
        self.tabs = ttk.Notebook(root)
        self._build_projects()
        self._build_sessions()
        self._build_usage()
        self.tabs.select(1)  # type: ignore[no-untyped-call]
        self.message = ttk.Label(root, style="Note.TLabel", padding=(14, 0, 14, 10))
        self.message.pack(side="bottom", fill="x")
        self.tabs.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        self._update_buttons()
        self._tick()
        self.refresh()

    # --- layout ------------------------------------------------------------------

    def _style(self) -> None:
        style = ttk.Style(self.root)
        background = style.lookup("TFrame", "background")
        self.root.configure(background=background)
        style.configure("Treeview", rowheight=round(self.root.winfo_fpixels("18p")))
        style.configure("State.TLabel", font=("Segoe UI Semibold", 14))
        style.configure("Note.TLabel", foreground="#5c5c5c")
        style.configure("Warning.TLabel", foreground="#8a4b00")
        style.configure("Empty.TLabel", foreground="#5c5c5c", background="white")

    def _build_header(self) -> None:
        header = ttk.Frame(self.root, padding=(14, 12))
        header.pack(fill="x")
        text = ttk.Frame(header)
        text.pack(side="left", fill="x", expand=True)
        self.state_label = ttk.Label(text, style="State.TLabel")
        self.state_label.pack(anchor="w")
        self.detail_label = ttk.Label(text, style="Note.TLabel")
        self.detail_label.pack(anchor="w")
        self.log_button = ttk.Button(header, text="Xem log", command=self.open_log)
        self.restart_button = ttk.Button(header, text="Khởi động lại", command=self.restart)
        self.stop_button = ttk.Button(header, text="Tắt", command=self.stop)
        self.start_button = ttk.Button(header, text="Bật", command=self.start)
        for button in (self.log_button, self.restart_button, self.stop_button, self.start_button):
            button.pack(side="right", padx=(6, 0))

    def _tab(self, title: str) -> ttk.Frame:
        frame = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(frame, text=f"  {title}  ")
        return frame

    def _build_sessions(self) -> None:
        tab = self._tab("Session")
        bar = ttk.Frame(tab)
        bar.pack(side="bottom", fill="x", pady=(10, 0))
        self.new_button = ttk.Button(bar, text="Tạo mới…", command=self.new_session)
        self.continue_button = ttk.Button(bar, text="Mở tiếp", command=self.continue_session)
        self.interrupt_button = ttk.Button(bar, text="Dừng lượt", command=self.interrupt)
        self.end_button = ttk.Button(bar, text="Đóng session", command=self.end_session)
        for button in (
            self.new_button,
            self.continue_button,
            self.interrupt_button,
            self.end_button,
        ):
            button.pack(side="left", padx=(0, 6))
        self.session_table = Table(
            tab,
            [
                ("Tên", 320, False),
                ("Dự án", 170, False),
                ("Loại", 70, False),
                ("Trạng thái", 110, False),
                ("Lần cuối", 120, False),
            ],
        )
        self.session_table.pack(fill="both", expand=True)
        self.session_table.tree.bind("<<TreeviewSelect>>", lambda _: self._update_buttons())

    def _build_projects(self) -> None:
        tab = self._tab("Dự án")
        bar = ttk.Frame(tab)
        bar.pack(side="bottom", fill="x", pady=(10, 0))
        self.add_button = ttk.Button(bar, text="Thêm thư mục…", command=self.add_project)
        self.remove_button = ttk.Button(bar, text="Bỏ khỏi danh sách", command=self.remove_project)
        self.add_button.pack(side="left", padx=(0, 6))
        self.remove_button.pack(side="left")
        self.project_note = ttk.Label(bar, style="Warning.TLabel")
        self.project_note.pack(side="left", padx=12)
        self.project_table = Table(
            tab, [("Dự án", 220, False), ("Thư mục", 420, False), ("Trạng thái", 150, False)]
        )
        self.project_table.pack(fill="both", expand=True)
        self.project_table.tree.bind("<<TreeviewSelect>>", lambda _: self._update_buttons())

    def _build_usage(self) -> None:
        tab = self.usage_tab = self._tab("Mức sử dụng")
        self.limits_label = ttk.Label(
            tab, text="Đang đọc hạn mức Claude…", wraplength=_scaled(tab, 820)
        )
        self.limits_label.pack(anchor="w", pady=(0, 12))
        self.tabs.bind("<<NotebookTabChanged>>", lambda _: self._read_limits())
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 10))
        self.period = tk.StringVar(value="7 ngày")
        self.group = tk.StringVar(value=BY_DAY)
        for label, variable, values in (
            ("Thời gian", self.period, list(PERIODS)),
            ("Xem theo", self.group, [BY_DAY, BY_PROJECT, BY_SESSION]),
        ):
            ttk.Label(bar, text=label).pack(side="left", padx=(0, 6))
            box = ttk.Combobox(
                bar, textvariable=variable, values=values, state="readonly", width=12
            )
            box.pack(side="left", padx=(0, 16))
            box.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        ttk.Label(tab, text=USAGE_NOTE, style="Note.TLabel", wraplength=_scaled(tab, 820)).pack(
            side="bottom", anchor="w", pady=(8, 0)
        )
        self.usage_total = ttk.Label(tab)
        self.usage_total.pack(side="bottom", anchor="w", pady=(8, 0))
        self.usage_table = Table(
            tab,
            [
                ("Mục", 320, False),
                ("Lượt trả lời", 100, True),
                ("Token vào mới", 130, True),
                ("Token ra", 110, True),
                ("Đọc lại từ cache", 140, True),
            ],
        )
        self.usage_table.pack(fill="both", expand=True)

    # --- background work -----------------------------------------------------------

    def _tick(self) -> None:
        while not self._done.empty():
            try:
                self._done.get_nowait()()
            except Exception as exc:  # one bad result must not stop the window
                self._say(f"Lỗi hiển thị: {exc}")
        if self._closing and not self._busy:
            self.root.destroy()
            return
        self.root.after(100, self._tick)

    def _background(self, work: Callable[[], Callable[[], None]]) -> None:
        """Run `work` off the window's thread, and what it returns on it."""

        def run() -> None:
            self._done.put(work())

        threading.Thread(target=run, daemon=True).start()

    def _act(self, doing: str, done: str, action: Callable[[], object]) -> None:
        if self._busy:
            return
        self._busy = doing
        self._say(f"{doing}…")
        self._update_buttons()

        def work() -> Callable[[], None]:
            try:
                action()
            except Exception as exc:
                known = isinstance(exc, (ManagerError, SetupError))
                error = str(exc) if known else f"{type(exc).__name__}: {exc}"
                return lambda: self._finish("", error)
            return lambda: self._finish(done, "")

        self._background(work)

    def _finish(self, done: str, error: str) -> None:
        self._busy = ""
        self._say(done)
        self._update_buttons()
        if error and not self._closing:
            self._say("Chưa thực hiện được.")
            messagebox.showerror(TITLE, error, parent=self.root)
        self.refresh()

    def _say(self, text: str) -> None:
        self.message.configure(text=text)

    def close(self) -> None:
        """An action that has begun is finished first: a restart cut in half
        would leave the agent off."""
        self._closing = True
        self.root.withdraw()

    # --- reading -------------------------------------------------------------------

    def refresh(self) -> None:
        if self._reading:
            self._read_again = True
            return
        if self._timer:
            self.root.after_cancel(self._timer)
        self._reading, self._read_again = True, False
        by, days = self.group.get(), PERIODS[self.period.get()]

        def work() -> Callable[[], None]:
            try:
                agent = self.manager.state()
                projects = self.manager.projects()
                sessions = self.manager.sessions()
                usage = self.manager.usage(by, days)
                restart = self.manager.needs_restart()
            except Exception as exc:
                error = str(exc)
                return lambda: self._show_problem(error)

            def show() -> None:
                try:
                    self._show(agent, projects, sessions, usage, restart)
                finally:
                    self._read_done()

            return show

        self._background(work)

    def _read_done(self) -> None:
        self._reading = False
        self._timer = self.root.after(0 if self._read_again else REFRESH_MS, self.refresh)

    def _show_problem(self, error: str) -> None:
        self._say(f"Không đọc được dữ liệu: {error}")
        self._read_done()

    def _show(
        self,
        agent: AgentState,
        projects: list[Project],
        sessions: list[Session],
        usage: list[UsageRow],
        needs_restart: bool,
    ) -> None:
        self.agent, self.projects = agent, projects
        self.sessions = {s.session_id: s for s in sessions}
        color, label = STATES[agent.kind]
        self.state_label.configure(text=f"●  {label}", foreground=color)
        last = _when(agent.last_sync)
        self.detail_label.configure(
            text=agent.detail or (f"Kết nối lần cuối: {last}" if last else "Chưa kết nối lần nào")
        )
        self.session_table.fill(
            [
                (
                    s.session_id,
                    (
                        s.title,
                        s.project_id,
                        s.provider.capitalize(),
                        STATUS_LABELS.get(s.status, s.status),
                        _when(s.last_used),
                    ),
                )
                for s in sessions
            ],
            "Chưa có session nào. Bấm Tạo mới để bắt đầu."
            if projects
            else "Thêm dự án ở thẻ Dự án trước, rồi tạo session.",
        )
        is_on = agent.kind != STOPPED
        self.project_table.fill(
            [
                (
                    p.project_id,
                    (
                        p.project_id,
                        p.working_dir,
                        "Đang dùng" if p.active else "Chờ khởi động lại",
                    ),
                )
                for p in projects
            ],
            "Chưa có dự án nào. Bấm Thêm thư mục để chọn.",
        )
        self.project_note.configure(
            text="Danh sách đã đổi. Khởi động lại agent để áp dụng."
            if needs_restart and is_on
            else ""
        )
        self._show_usage(usage)
        self._show_limits()
        self._read_limits()
        self._update_buttons()

    def _read_limits(self) -> None:
        """Ask Claude when the tab is open and what is shown has grown old."""
        if self._limits_reading or self.tabs.select() != str(self.usage_tab):  # type: ignore[no-untyped-call]
            return
        now = datetime.now().astimezone()
        ended = any(limit.resets_at and limit.resets_at <= now for limit in self._limits)
        age = time.monotonic() - self._limits_read_at
        if age < (LIMITS_RETRY_SECONDS if ended else LIMITS_SECONDS):
            return
        self._limits_reading = True

        def work() -> Callable[[], None]:
            try:
                limits = self.manager.limits()
            except Exception as exc:
                known = isinstance(exc, (LimitsError, ManagerError))
                problem = str(exc) if known else NOT_READ
                return lambda: self._limits_done([], problem)
            return lambda: self._limits_done(limits, "")

        self._background(work)

    def _limits_done(self, limits: list[Limit], problem: str) -> None:
        self._limits, self._limits_problem = limits, problem
        self._limits_read_at = time.monotonic()
        self._limits_reading = False
        self._show_limits()

    def _show_limits(self) -> None:
        """Also on every refresh, so the time left keeps counting."""
        if self._limits_problem:
            self.limits_label.configure(text=self._limits_problem, style="Warning.TLabel")
        elif self._limits:
            now = datetime.now().astimezone()
            lines = [
                f"{limit.label}: đã dùng {limit.percent:.0f}%  ·  "
                f"{_reset_text(limit.resets_at, now)}"
                for limit in self._limits
            ]
            text = "\n".join(["Hạn mức Claude", *lines])
            self.limits_label.configure(text=text, style="TLabel")

    def _show_usage(self, rows: list[UsageRow]) -> None:
        def cells(row: UsageRow) -> tuple[str, ...]:
            return tuple(_number(n) for n in (row.replies, row.fresh, row.output, row.cached))

        def name(label: str) -> str:
            if self.group.get() != BY_DAY:
                return label
            with contextlib.suppress(ValueError):
                return datetime.fromisoformat(label).strftime("%d/%m/%Y")
            return label

        self.usage_table.fill(
            [(row.label, (name(row.label), *cells(row))) for row in rows],
            "Không có lượt dùng Claude nào trong thời gian này.",
        )
        total = UsageRow("")
        for row in rows:
            total.replies += row.replies
            total.fresh += row.fresh
            total.output += row.output
            total.cached += row.cached
        replies, fresh, output, cached = cells(total)
        self.usage_total.configure(
            text=f"Tổng: {replies} lượt  ·  {fresh} token vào mới  ·  {output} token ra"
            f"  ·  {cached} đọc lại từ cache"
        )

    # --- buttons ---------------------------------------------------------------------

    def _chosen(self) -> Session | None:
        return self.sessions.get(self.session_table.selected())

    def _update_buttons(self) -> None:
        free = not self._busy
        is_on = self.agent.kind != STOPPED
        can_send = free and self.agent.kind in (RUNNING, OFFLINE)
        chosen = self._chosen()
        status = chosen.status if chosen else ""
        for button, enabled in (
            (self.start_button, free and not is_on),
            (self.stop_button, free and is_on),
            (self.restart_button, free and is_on),
            (self.new_button, can_send and any(p.active for p in self.projects)),
            (self.continue_button, can_send and status in ("CLOSED", "ERROR", EXISTING)),
            (self.interrupt_button, can_send and status in BUSY),
            (self.end_button, can_send and status in LIVE),
            (self.add_button, free),
            (self.remove_button, free and bool(self.project_table.selected())),
        ):
            button.state(["!disabled" if enabled else "disabled"])

    def _ask(self, question: str) -> bool:
        return bool(messagebox.askyesno(TITLE, question, parent=self.root))

    def _may_interrupt(self, what: str) -> bool:
        """Ask before the agent goes down while a session is working."""
        busy = self.manager.busy_sessions() if self.agent.kind != STOPPED else 0
        return not busy or self._ask(
            f"{busy} session đang chạy và lượt đó sẽ bị ngắt giữa chừng. {what}?"
        )

    def start(self) -> None:
        self._act("Đang bật agent", "Đã bật. Agent đang kết nối.", self.manager.start)

    def stop(self) -> None:
        if self._may_interrupt("Vẫn tắt agent"):
            self._act("Đang tắt agent", "Đã tắt agent.", self.manager.stop)

    def restart(self) -> None:
        if self._may_interrupt("Vẫn khởi động lại"):
            self._act(
                "Đang khởi động lại agent",
                "Đã khởi động lại. Agent đang kết nối.",
                self.manager.start,
            )

    def open_log(self) -> None:
        if self.manager.log_file.exists():
            os.startfile(self.manager.log_file)
        else:
            messagebox.showinfo(TITLE, "Chưa có log. Agent chưa chạy lần nào.", parent=self.root)

    def add_project(self) -> None:
        folder = filedialog.askdirectory(parent=self.root, title="Chọn thư mục dự án")
        if folder:
            self._change_projects(
                "Đang thêm dự án", "Đã thêm dự án.", lambda: self.manager.add_project(folder)
            )

    def remove_project(self) -> None:
        project_id = self.project_table.selected()
        if project_id and self._ask(
            f"Bỏ {project_id} khỏi danh sách?\n\n"
            "Thư mục và mã nguồn giữ nguyên. Session của dự án này sẽ không mở tiếp được "
            "cho tới khi thêm lại."
        ):
            self._change_projects(
                "Đang bỏ dự án",
                f"Đã bỏ {project_id}.",
                lambda: self.manager.remove_project(project_id),
            )

    def _change_projects(self, doing: str, done: str, change: Callable[[], object]) -> None:
        """The agent reads the list when it starts, so it is restarted, unless
        that would cut off a session and the user would rather wait."""
        restart = self.agent.kind != STOPPED and self._may_interrupt(
            "Khởi động lại agent ngay để áp dụng (chọn No để áp dụng sau)"
        )

        def action() -> None:
            change()
            if restart:
                self.manager.start()

        self._act(doing, done + (" Agent đang khởi động lại." if restart else ""), action)

    def new_session(self) -> None:
        dialog = NewSession(self.root, [p.project_id for p in self.projects if p.active])
        if dialog.result is not None:
            project_id, provider, title = dialog.result
            self._act(
                "Đang tạo session",
                "Đã tạo session.",
                lambda: self.manager.new_session(project_id, provider, title),
            )

    def continue_session(self) -> None:
        session = self._chosen()
        if session is None:
            return
        if session.in_use and not self._ask(
            f"“{session.title}” có vẻ đang mở ở nơi khác (VS Code hoặc terminal).\n\n"
            "Dùng một session ở hai nơi cùng lúc sẽ làm rối nội dung. Vẫn mở tiếp?"
        ):
            return
        self._act(
            "Đang mở session",
            "Đã mở session. Có thể gửi lệnh từ Google Sheet hoặc app.",
            lambda: self.manager.continue_session(session),
        )

    def interrupt(self) -> None:
        session = self._chosen()
        if session is not None:
            self._act("Đang dừng lượt", "Đã yêu cầu dừng.", lambda: self.manager.interrupt(session))

    def end_session(self) -> None:
        session = self._chosen()
        if session is None:
            return
        if session.status in BUSY and not self._ask(f"“{session.title}” đang chạy. Vẫn đóng?"):
            return
        self._act(
            "Đang đóng session",
            "Đã đóng. Bấm Mở tiếp khi cần dùng lại.",
            lambda: self.manager.close_session(session),
        )


class NewSession(tk.Toplevel):
    """Asks for the project, the CLI and a name. `result` is None when cancelled."""

    def __init__(self, parent: tk.Tk, projects: list[str]) -> None:
        super().__init__(parent)
        self.result: tuple[str, str, str] | None = None
        self.title("Tạo session")
        self.resizable(False, False)
        self.transient(parent)
        self.project = tk.StringVar(value=projects[0] if projects else "")
        self.provider = tk.StringVar(value="Claude")
        self.name = tk.StringVar()
        body = ttk.Frame(self, padding=16)
        body.pack()
        name = ttk.Entry(body, textvariable=self.name, width=36)
        fields: list[tuple[str, ttk.Widget]] = [
            ("Dự án", self._choice(body, self.project, projects)),
            ("Loại", self._choice(body, self.provider, ["Claude", "Codex"])),
            ("Tên (tùy chọn)", name),
        ]
        for row, (label, widget) in enumerate(fields):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", pady=5, padx=(0, 12))
            widget.grid(row=row, column=1, sticky="ew", pady=5)
        buttons = ttk.Frame(body)
        buttons.grid(row=len(fields), column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Tạo", command=self.accept, default="active").pack(side="left")
        ttk.Button(buttons, text="Hủy", command=self.destroy).pack(side="left", padx=(6, 0))
        self.bind("<Return>", lambda _: self.accept())
        self.bind("<Escape>", lambda _: self.destroy())
        self.geometry(f"+{parent.winfo_rootx() + 80}+{parent.winfo_rooty() + 80}")
        name.focus_set()
        self.grab_set()
        self.wait_window()

    def _choice(self, parent: tk.Misc, variable: tk.StringVar, values: list[str]) -> ttk.Combobox:
        return ttk.Combobox(parent, textvariable=variable, values=values, state="readonly")

    def accept(self) -> None:
        self.result = (self.project.get(), self.provider.get().lower(), self.name.get().strip())
        self.destroy()


def main() -> None:
    with contextlib.suppress(AttributeError, OSError):
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # else the text is blurred
    with contextlib.suppress(AttributeError, OSError):
        # Else the taskbar shows the icon of Python.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("RemoteAICli.Manager")
    root = tk.Tk()
    try:
        ManagerWindow(root, Manager())
    except Exception as exc:  # pythonw has no console to print it to
        messagebox.showerror(TITLE, f"Không mở được cửa sổ quản lý: {exc}")
        raise SystemExit(1) from exc
    root.mainloop()


if __name__ == "__main__":
    main()
