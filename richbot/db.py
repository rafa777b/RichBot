"""SQLite com WAL, transações explícitas e migrações reversíveis."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .util import now_ms

MIGRATIONS = Path(__file__).parent / "migrations"


class Database:
    """Uma conexão protegida por lock. Nunca faça rede dentro de tx()."""

    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")

    @contextmanager
    def tx(self) -> Iterator[None]:
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outer:
                    self._conn.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self._conn.execute("COMMIT")

    def run(self, sql: str, args: Sequence[Any] = ()) -> int:
        with self._lock:
            return self._conn.execute(sql, args).rowcount

    def insert(self, sql: str, args: Sequence[Any] = ()) -> int:
        with self._lock:
            return int(self._conn.execute(sql, args).lastrowid or 0)

    def all(self, sql: str, args: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
            return dict(row) if row else None

    def scalar(self, sql: str, args: Sequence[Any] = ()) -> Any:
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
            return row[0] if row else None

    def backup_to(self, target: str) -> None:
        with self._lock:
            dest = sqlite3.connect(target)
            try:
                self._conn.backup(dest)
            finally:
                dest.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- migrações ---
    def version(self) -> int:
        self.run("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, at INTEGER NOT NULL)")
        return int(self.scalar("SELECT COALESCE(MAX(version),0) FROM schema_version"))

    def migrate(self, target: int | None = None) -> int:
        ups = {int(p.name[:4]): p for p in sorted(MIGRATIONS.glob("*.up.sql"))}
        latest = max(ups)
        target = latest if target is None else target
        if not 0 <= target <= latest:
            raise ValueError("versão de migração inexistente")
        current = self.version()
        if current > latest:
            raise RuntimeError("banco mais novo que o código; não é seguro continuar")
        while current < target:
            current += 1
            self._apply(ups[current], f"INSERT INTO schema_version VALUES ({current},{now_ms()});")  # noqa: S608  # nosec B608
        while current > target:
            down = ups[current].with_name(ups[current].name.replace(".up.", ".down."))
            self._apply(down, f"DELETE FROM schema_version WHERE version={current};")  # noqa: S608  # nosec B608
            current -= 1
        return current

    def _apply(self, path: Path, bookkeeping: str) -> None:
        with self._lock:
            try:
                self._conn.executescript(f"BEGIN IMMEDIATE;\n{path.read_text('utf-8')}\n{bookkeeping}\nCOMMIT;")
            except sqlite3.Error:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
