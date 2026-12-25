from __future__ import annotations

import json
import sqlite3
import zlib
from pathlib import Path
from typing import Any

from sentinel.models import ChangeEvent, EvmTarget, GitTarget, ProgramSnapshot, utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS kv_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS programs_current (
    slug TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    project TEXT NOT NULL,
    updated_date TEXT,
    is_paused INTEGER NOT NULL,
    max_bounty REAL NOT NULL,
    content_hash TEXT NOT NULL,
    snapshot_zlib BLOB NOT NULL,
    missing_ticks INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS program_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL,
    revision_num INTEGER NOT NULL,
    updated_date TEXT,
    content_hash TEXT NOT NULL,
    snapshot_zlib BLOB NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE(slug, content_hash)
);

CREATE INDEX IF NOT EXISTS idx_revisions_slug_id ON program_revisions(slug, id DESC);

CREATE TABLE IF NOT EXISTS scope_targets (
    target_key TEXT NOT NULL,
    slug TEXT NOT NULL,
    plane TEXT NOT NULL,
    target_json TEXT NOT NULL,
    PRIMARY KEY (target_key, slug)
);

CREATE INDEX IF NOT EXISTS idx_scope_targets_plane ON scope_targets(plane, target_key);

CREATE TABLE IF NOT EXISTS watcher_state (
    target_key TEXT PRIMARY KEY,
    plane TEXT NOT NULL,
    etag TEXT,
    state_json TEXT NOT NULL,
    last_checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT NOT NULL UNIQUE,
    priority TEXT NOT NULL,
    event_type TEXT NOT NULL,
    slug TEXT NOT NULL,
    event_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    delivered_at TEXT,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_outbox_pending
    ON events_outbox(delivered_at, next_attempt_at, id);
"""


def _compress_snapshot(snapshot: ProgramSnapshot) -> bytes:
    raw = snapshot.model_dump_json().encode("utf-8")
    return zlib.compress(raw, level=6)


def _decompress_snapshot(blob: bytes) -> ProgramSnapshot:
    raw = zlib.decompress(blob).decode("utf-8")
    return ProgramSnapshot.model_validate_json(raw)


class SentinelStore:
    """SQLite WAL state store with zstd/zlib revision history and transactional outbox."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self.conn.execute("PRAGMA busy_timeout=5000;")
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> SentinelStore:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM kv_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO kv_meta (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, now),
            )

    def get_program(self, slug: str) -> ProgramSnapshot | None:
        row = self.conn.execute(
            "SELECT snapshot_zlib FROM programs_current WHERE slug = ?", (slug,)
        ).fetchone()
        if not row:
            return None
        return _decompress_snapshot(row["snapshot_zlib"])

    def get_all_active_programs_meta(self) -> dict[str, dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT slug, kind, project, updated_date, is_paused, max_bounty, missing_ticks "
            "FROM programs_current WHERE is_active = 1"
        ).fetchall()
        return {str(r["slug"]): dict(r) for r in rows}

    def get_last_two_revisions(
        self, slug: str
    ) -> tuple[ProgramSnapshot | None, ProgramSnapshot | None]:
        rows = self.conn.execute(
            "SELECT snapshot_zlib FROM program_revisions WHERE slug = ? ORDER BY id DESC LIMIT 2",
            (slug,),
        ).fetchall()
        if not rows:
            return None, None
        if len(rows) == 1:
            return None, _decompress_snapshot(rows[0]["snapshot_zlib"])
        return (
            _decompress_snapshot(rows[1]["snapshot_zlib"]),
            _decompress_snapshot(rows[0]["snapshot_zlib"]),
        )

    def commit_program_update(
        self,
        snapshot: ProgramSnapshot,
        events: list[ChangeEvent],
        git_targets: list[GitTarget],
        evm_targets: list[EvmTarget],
        *,
        enqueue_alerts: bool = True,
    ) -> int:
        """Atomically persist program snapshot, revision history, targets, and outbox events."""
        now = utc_now_iso()
        c_hash = snapshot.canonical_hash()
        blob = _compress_snapshot(snapshot)
        inserted_events = 0

        with self.conn:
            self.conn.execute(
                """
                INSERT INTO programs_current (
                    slug, kind, project, updated_date, is_paused, max_bounty,
                    content_hash, snapshot_zlib, missing_ticks, is_active, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 1, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    kind=excluded.kind,
                    project=excluded.project,
                    updated_date=excluded.updated_date,
                    is_paused=excluded.is_paused,
                    max_bounty=excluded.max_bounty,
                    content_hash=excluded.content_hash,
                    snapshot_zlib=excluded.snapshot_zlib,
                    missing_ticks=0,
                    is_active=1,
                    last_seen_at=excluded.last_seen_at
                """,
                (
                    snapshot.slug,
                    snapshot.kind,
                    snapshot.project,
                    snapshot.updated_date,
                    1 if snapshot.is_paused else 0,
                    snapshot.max_bounty,
                    c_hash,
                    blob,
                    now,
                ),
            )

            rev_row = self.conn.execute(
                "SELECT COALESCE(MAX(revision_num), 0) AS m FROM program_revisions WHERE slug = ?",
                (snapshot.slug,),
            ).fetchone()
            next_rev = int(rev_row["m"]) + 1
            self.conn.execute(
                """
                INSERT OR IGNORE INTO program_revisions (
                    slug, revision_num, updated_date, content_hash, snapshot_zlib, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (snapshot.slug, next_rev, snapshot.updated_date, c_hash, blob, now),
            )

            self.conn.execute("DELETE FROM scope_targets WHERE slug = ?", (snapshot.slug,))
            for gt in git_targets:
                self.conn.execute(
                    "INSERT INTO scope_targets (target_key, slug, plane, target_json) VALUES (?, ?, 'git', ?)",
                    (gt.target_key, snapshot.slug, gt.model_dump_json()),
                )
            for et in evm_targets:
                self.conn.execute(
                    "INSERT INTO scope_targets (target_key, slug, plane, target_json) VALUES (?, ?, 'evm', ?)",
                    (et.target_key, snapshot.slug, et.model_dump_json()),
                )

            if enqueue_alerts:
                for ev in events:
                    cur = self.conn.execute(
                        """
                        INSERT OR IGNORE INTO events_outbox (
                            dedupe_key, priority, event_type, slug, event_json,
                            created_at, attempts, next_attempt_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (
                            ev.dedupe_key,
                            ev.priority.value,
                            ev.event_type.value,
                            ev.slug,
                            ev.model_dump_json(),
                            ev.created_at,
                            now,
                        ),
                    )
                    inserted_events += cur.rowcount

        return inserted_events

    def enqueue_events(self, events: list[ChangeEvent]) -> int:
        if not events:
            return 0
        now = utc_now_iso()
        inserted = 0
        with self.conn:
            for ev in events:
                cur = self.conn.execute(
                    """
                    INSERT OR IGNORE INTO events_outbox (
                        dedupe_key, priority, event_type, slug, event_json,
                        created_at, attempts, next_attempt_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        ev.dedupe_key,
                        ev.priority.value,
                        ev.event_type.value,
                        ev.slug,
                        ev.model_dump_json(),
                        ev.created_at,
                        now,
                    ),
                )
                inserted += cur.rowcount
        return inserted

    def increment_missing_and_deactivate(
        self, missing_slugs: list[str], threshold: int
    ) -> list[ProgramSnapshot]:
        """Increment missing_ticks for absent slugs; return newly deactivated programs."""
        if not missing_slugs:
            return []
        deactivated: list[ProgramSnapshot] = []
        with self.conn:
            for slug in missing_slugs:
                row = self.conn.execute(
                    "SELECT missing_ticks, snapshot_zlib FROM programs_current "
                    "WHERE slug = ? AND is_active = 1",
                    (slug,),
                ).fetchone()
                if not row:
                    continue
                new_missing = int(row["missing_ticks"]) + 1
                if new_missing >= threshold:
                    self.conn.execute(
                        "UPDATE programs_current SET missing_ticks = ?, is_active = 0 WHERE slug = ?",
                        (new_missing, slug),
                    )
                    deactivated.append(_decompress_snapshot(row["snapshot_zlib"]))
                else:
                    self.conn.execute(
                        "UPDATE programs_current SET missing_ticks = ? WHERE slug = ?",
                        (new_missing, slug),
                    )
        return deactivated

    def get_targets_by_plane(
        self, plane: str
    ) -> tuple[list[dict[str, Any]], dict[str, list[tuple[str, str, str]]]]:
        """Return unique target dicts for a plane and target_key -> [(slug, project, url)]."""
        rows = self.conn.execute(
            """
            SELECT st.target_key, st.target_json, pc.slug, pc.project, pc.kind
            FROM scope_targets st
            JOIN programs_current pc ON pc.slug = st.slug
            WHERE st.plane = ? AND pc.is_active = 1
            """,
            (plane,),
        ).fetchall()
        unique_targets: dict[str, dict[str, Any]] = {}
        slug_map: dict[str, list[tuple[str, str, str]]] = {}
        for r in rows:
            tkey = str(r["target_key"])
            if tkey not in unique_targets:
                unique_targets[tkey] = json.loads(r["target_json"])
            url = f"https://immunefi.com/{r['kind']}/{r['slug']}/scope/"
            slug_map.setdefault(tkey, []).append((str(r["slug"]), str(r["project"]), url))
        return list(unique_targets.values()), slug_map

    def get_watcher_states(
        self, plane: str
    ) -> dict[str, tuple[str | None, dict[str, Any], str]]:
        rows = self.conn.execute(
            "SELECT target_key, etag, state_json, last_checked_at FROM watcher_state WHERE plane = ?",
            (plane,),
        ).fetchall()
        out: dict[str, tuple[str | None, dict[str, Any], str]] = {}
        for r in rows:
            out[str(r["target_key"])] = (
                r["etag"],
                json.loads(r["state_json"]),
                str(r["last_checked_at"]),
            )
        return out

    def upsert_watcher_state(
        self, target_key: str, plane: str, etag: str | None, state: dict[str, Any]
    ) -> None:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO watcher_state (target_key, plane, etag, state_json, last_checked_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(target_key) DO UPDATE SET
                    etag=excluded.etag,
                    state_json=excluded.state_json,
                    last_checked_at=excluded.last_checked_at
                """,
                (target_key, plane, etag, json.dumps(state), now),
            )

    def fetch_due_outbox(self, limit: int = 20) -> list[tuple[int, ChangeEvent, int]]:
        now = utc_now_iso()
        rows = self.conn.execute(
            """
            SELECT id, event_json, attempts
            FROM events_outbox
            WHERE delivered_at IS NULL AND next_attempt_at <= ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (now, limit),
        ).fetchall()
        return [
            (int(r["id"]), ChangeEvent.model_validate_json(r["event_json"]), int(r["attempts"]))
            for r in rows
        ]

    def mark_outbox_delivered(self, row_id: int) -> None:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute(
                "UPDATE events_outbox SET delivered_at = ?, last_error = NULL WHERE id = ?",
                (now, row_id),
            )

    def mark_outbox_failed(
        self, row_id: int, attempts: int, next_attempt_iso: str, error: str
    ) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE events_outbox SET attempts = ?, next_attempt_at = ?, last_error = ? WHERE id = ?",
                (attempts, next_attempt_iso, error[:500], row_id),
            )

    def get_stats(self) -> dict[str, Any]:
        active_programs = self.conn.execute(
            "SELECT COUNT(*) FROM programs_current WHERE is_active = 1"
        ).fetchone()[0]
        revisions = self.conn.execute("SELECT COUNT(*) FROM program_revisions").fetchone()[0]
        git_targets = self.conn.execute(
            "SELECT COUNT(DISTINCT target_key) FROM scope_targets WHERE plane = 'git'"
        ).fetchone()[0]
        evm_targets = self.conn.execute(
            "SELECT COUNT(DISTINCT target_key) FROM scope_targets WHERE plane = 'evm'"
        ).fetchone()[0]
        pending_outbox = self.conn.execute(
            "SELECT COUNT(*) FROM events_outbox WHERE delivered_at IS NULL"
        ).fetchone()[0]
        delivered_outbox = self.conn.execute(
            "SELECT COUNT(*) FROM events_outbox WHERE delivered_at IS NOT NULL"
        ).fetchone()[0]
        return {
            "active_programs": int(active_programs),
            "total_revisions": int(revisions),
            "git_targets": int(git_targets),
            "evm_targets": int(evm_targets),
            "pending_outbox": int(pending_outbox),
            "delivered_outbox": int(delivered_outbox),
            "seeded_at": self.get_meta("seeded_at"),
            "last_immunefi_ok_at": self.get_meta("last_immunefi_ok_at"),
            "last_reconcile_at": self.get_meta("last_reconcile_at"),
            "rsc_consecutive_failures": int(self.get_meta("rsc_consecutive_failures", "0") or 0),
        }
