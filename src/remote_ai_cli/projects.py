"""Project registry (S1-2): machine-A config is the authoritative whitelist.

Nothing in the sheet or in command payloads may add or enable a project.
Projects are declared in config.yaml and synced into SQLite on every boot;
rows removed from the config are marked not-allowed (kept for history).
"""

from __future__ import annotations

import logging

from remote_ai_cli.config import AppConfig
from remote_ai_cli.db import Database

logger = logging.getLogger(__name__)


class ProjectRegistry:
    def __init__(self, cfg: AppConfig, db: Database) -> None:
        self.cfg = cfg
        self.db = db

    def sync(self) -> None:
        """Replace the allowed set from config (upsert + revoke removed)."""
        # All configured projects are allowed; remove from config to revoke.
        for p in self.cfg.agent.projects:
            self.db.execute(
                """INSERT INTO projects (project_id, host_id, name, working_dir, allowed)
                   VALUES (?, ?, ?, ?, 1)
                   ON CONFLICT(project_id) DO UPDATE SET
                     host_id = excluded.host_id,
                     name = excluded.name,
                     working_dir = excluded.working_dir,
                     allowed = 1""",
                (p.project_id, self.cfg.host.id, p.name, p.working_dir),
            )
        configured = [p.project_id for p in self.cfg.agent.projects]
        rows = self.db.query("SELECT project_id FROM projects WHERE allowed = 1")
        for row in rows:
            if row["project_id"] not in configured:
                self.db.execute(
                    "UPDATE projects SET allowed = 0 WHERE project_id = ?",
                    (row["project_id"],),
                )
                logger.info("Project %s removed from config — revoked", row["project_id"])
