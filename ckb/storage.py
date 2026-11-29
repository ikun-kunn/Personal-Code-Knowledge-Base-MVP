"""SQLite storage for the disposable, source-linked knowledge index."""

from __future__ import annotations

import sqlite3
import hashlib
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from os.path import normcase
from pathlib import Path

from .model import Entry
from .structure import (
    FILE_FINGERPRINT, ForeignModule, ForeignStructure, ImportRef, PythonModule, PythonStructure,
    STRUCTURE_LANGUAGES, Symbol,
)


_SCHEMA_OBJECTS = {"files", "entries", "entries_path", "entries_kind_status",
                   "entries_fts", "index_metadata", "python_modules",
                   "python_symbols", "python_imports", "python_modules_name",
                   "python_symbols_path", "python_imports_path", "foreign_modules",
                   "foreign_symbols", "foreign_imports", "foreign_modules_name",
                   "foreign_symbols_path", "foreign_imports_path",
                   "card_anchors", "card_usage", "card_evidence", "card_evidence_target"}
_DATA_TABLES = {"files", "entries", "entries_fts"}
_PYTHON_GRAPH_TABLES = {"python_modules", "python_symbols", "python_imports"}
_FOREIGN_GRAPH_TABLES = {"foreign_modules", "foreign_symbols", "foreign_imports"}
_SCHEMA_VERSION = "4"
_FOREIGN_SCHEMA_VERSION = "2"
_SYMBOL_FINGERPRINT_COLUMNS = {"fingerprint": "TEXT NOT NULL DEFAULT ''",
                               "fingerprint_kind": "TEXT NOT NULL DEFAULT ''",
                               "declaration_start_line": "INTEGER NOT NULL DEFAULT 0"}
_FINGERPRINT_COLUMNS = {
    "python_symbols": _SYMBOL_FINGERPRINT_COLUMNS,
    "foreign_symbols": _SYMBOL_FINGERPRINT_COLUMNS,
    "card_anchors": {"basis": "TEXT NOT NULL DEFAULT 'file_sha256'",
                     "current_basis": "TEXT NOT NULL DEFAULT ''",
                     "current_sha256": "TEXT NOT NULL DEFAULT ''",
                     "review_pending": "INTEGER NOT NULL DEFAULT 0"},
}
# A fresh database can be opened by several CLI/MCP processes at once. SQLite
# may report SQLITE_READONLY rather than a waitable SQLITE_BUSY while another
# connection creates the schema, so retry with an overall deadline. The short
# bootstrap wait is restored to the normal busy timeout after initialization.
_BOOTSTRAP_ATTEMPTS = 8
_BOOTSTRAP_BACKOFF = 0.02
_BOOTSTRAP_CONNECT_TIMEOUT = 5.0
_BOOTSTRAP_DEADLINE = 5.0
_RUNTIME_BUSY_TIMEOUT_MS = 30000
_SCHEMA = """
    CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, sha256 TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS entries (
        id INTEGER PRIMARY KEY, path TEXT NOT NULL, kind TEXT NOT NULL,
        status TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
        scope TEXT NOT NULL, content TEXT NOT NULL,
        start_line INTEGER NOT NULL, end_line INTEGER NOT NULL,
        pinned INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS entries_path ON entries(path);
    CREATE INDEX IF NOT EXISTS entries_kind_status ON entries(kind, status);
    CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
        title, summary, path, content, tokenize='trigram'
    );
    CREATE TABLE IF NOT EXISTS index_metadata (
        key TEXT PRIMARY KEY, value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS python_modules (
        path TEXT PRIMARY KEY REFERENCES files(path) ON DELETE CASCADE,
        module TEXT NOT NULL,
        is_package INTEGER NOT NULL CHECK (is_package IN (0, 1)),
        parse_error TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS python_modules_name ON python_modules(module);
    CREATE TABLE IF NOT EXISTS python_symbols (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL REFERENCES python_modules(path) ON DELETE CASCADE,
        name TEXT NOT NULL, qualified_name TEXT NOT NULL, kind TEXT NOT NULL,
        start_line INTEGER NOT NULL, end_line INTEGER NOT NULL,
        fingerprint TEXT NOT NULL DEFAULT '', fingerprint_kind TEXT NOT NULL DEFAULT '',
        declaration_start_line INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS python_symbols_path ON python_symbols(path);
    CREATE TABLE IF NOT EXISTS python_imports (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL REFERENCES python_modules(path) ON DELETE CASCADE,
        line INTEGER NOT NULL, module TEXT NOT NULL, name TEXT NOT NULL,
        level INTEGER NOT NULL, alias TEXT NOT NULL, kind TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS python_imports_path ON python_imports(path);
    CREATE TABLE IF NOT EXISTS foreign_modules (
        path TEXT PRIMARY KEY REFERENCES files(path) ON DELETE CASCADE,
        language TEXT NOT NULL CHECK (language <> 'python' AND length(language) > 0),
        module TEXT NOT NULL,
        parse_error TEXT NOT NULL,
        parser_available INTEGER NOT NULL CHECK (parser_available IN (0, 1))
    );
    CREATE INDEX IF NOT EXISTS foreign_modules_name ON foreign_modules(language, module);
    CREATE TABLE IF NOT EXISTS foreign_symbols (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL REFERENCES foreign_modules(path) ON DELETE CASCADE,
        name TEXT NOT NULL, qualified_name TEXT NOT NULL, kind TEXT NOT NULL,
        start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, language TEXT NOT NULL,
        fingerprint TEXT NOT NULL DEFAULT '', fingerprint_kind TEXT NOT NULL DEFAULT '',
        declaration_start_line INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS foreign_symbols_path ON foreign_symbols(path);
    CREATE TABLE IF NOT EXISTS foreign_imports (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL REFERENCES foreign_modules(path) ON DELETE CASCADE,
        line INTEGER NOT NULL, module TEXT NOT NULL, name TEXT NOT NULL,
        level INTEGER NOT NULL, alias TEXT NOT NULL, kind TEXT NOT NULL,
        language TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS foreign_imports_path ON foreign_imports(path);
    CREATE TABLE IF NOT EXISTS card_anchors (
        card_path TEXT NOT NULL,
        anchor_path TEXT NOT NULL,
        symbol TEXT NOT NULL DEFAULT '',
        sha256 TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL,
        basis TEXT NOT NULL DEFAULT 'file_sha256',
        current_basis TEXT NOT NULL DEFAULT '',
        current_sha256 TEXT NOT NULL DEFAULT '',
        review_pending INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (card_path, anchor_path, symbol)
    );
    CREATE TABLE IF NOT EXISTS card_usage (
        path TEXT PRIMARY KEY,
        hits INTEGER NOT NULL DEFAULT 0,
        last_used TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS card_evidence (
        card_path TEXT NOT NULL REFERENCES files(path) ON DELETE CASCADE,
        relation TEXT NOT NULL CHECK (relation IN ('anchor', 'test', 'depends_on', 'rule_check')),
        target_path TEXT NOT NULL,
        symbol TEXT NOT NULL DEFAULT '',
        source_line INTEGER NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (card_path, relation, target_path, symbol)
    );
    CREATE INDEX IF NOT EXISTS card_evidence_target ON card_evidence(target_path, relation);
"""


def _entry(row: sqlite3.Row) -> Entry:
    return Entry(row["path"], row["kind"], row["status"], row["title"],
                 row["summary"], row["scope"], row["content"],
                 row["start_line"], row["end_line"], pinned=bool(row["pinned"]))


def _metadata_version(connection: sqlite3.Connection, key: str, expected: str) -> bool:
    row = connection.execute(
        "SELECT value FROM index_metadata WHERE key = ?", (key,)
    ).fetchone()
    return row is not None and row[0] == expected


def _foreign_schema_current(connection: sqlite3.Connection, existing: set[str]) -> bool:
    if "index_metadata" not in existing:
        return False
    return _metadata_version(connection, "foreign_schema_version", _FOREIGN_SCHEMA_VERSION)


def _schema_current(connection: sqlite3.Connection, existing: set[str]) -> bool:
    return (_SCHEMA_OBJECTS <= existing
            and "index_metadata" in existing
            and _metadata_version(connection, "schema_version", _SCHEMA_VERSION)
            and _foreign_schema_current(connection, existing)
            and all(set(columns) <= {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                    for table, columns in _FINGERPRINT_COLUMNS.items()))


class IndexStore:
    """Own a single database connection; close it at the context boundary.

    Schema additions preserve existing index data. Every refresh writes the
    digest, documents, FTS rows, language structures and build fingerprint in the
    same transaction.
    """

    def __init__(self, root: Path):
        self.db = root.resolve() / ".ckb" / "index.sqlite3"
        self._connection: sqlite3.Connection | None = None
        self._writer = False

    def __enter__(self) -> IndexStore:
        if not self.db.parent.exists():
            raise ValueError("Run `ckb init` in the project first.")
        if normcase(str(self.db.resolve())) != normcase(str(self.db)):
            raise ValueError("Index path must not redirect through a symlink")
        deadline = time.monotonic() + _BOOTSTRAP_DEADLINE
        for attempt in range(_BOOTSTRAP_ATTEMPTS):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise sqlite3.OperationalError("schema bootstrap timed out")
            connection = sqlite3.connect(self.db, timeout=min(_BOOTSTRAP_CONNECT_TIMEOUT, remaining),
                                         isolation_level=None)
            connection.row_factory = sqlite3.Row
            try:
                self._bootstrap(connection)
                connection.execute(f"PRAGMA busy_timeout = {_RUNTIME_BUSY_TIMEOUT_MS}")
                self._connection = connection
                return self
            except sqlite3.OperationalError as exc:
                connection.close()
                message = str(exc).lower()
                delay = _BOOTSTRAP_BACKOFF * (attempt + 1)
                if (attempt + 1 >= _BOOTSTRAP_ATTEMPTS
                        or not ("locked" in message or "readonly" in message)
                        or time.monotonic() + delay >= deadline):
                    raise
                time.sleep(delay)
            except BaseException:
                connection.close()
                raise
        raise AssertionError("schema bootstrap retries exhausted")

    @staticmethod
    def _bootstrap(connection: sqlite3.Connection) -> None:
        connection.execute("PRAGMA foreign_keys = ON")
        # WAL lets readers keep a consistent snapshot while a refresh writes.
        # Filesystems that cannot support WAL keep their existing journal mode.
        mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() == "wal":
            connection.execute("PRAGMA synchronous = NORMAL")
        existing = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')"
        )}
        base_current = ("index_metadata" in existing
                        and _metadata_version(connection, "schema_version", _SCHEMA_VERSION))
        if not _schema_current(connection, existing):
            # Existing MVP databases need only additive schema changes.
            # Read-only calls on an initialized index avoid a writer lock.
            connection.execute("BEGIN IMMEDIATE")
            # Recheck after taking the lock: another CLI or MCP process
            # might have recovered the schema while we were waiting.
            existing = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')"
            )}
            if _schema_current(connection, existing):
                connection.commit()
                return
            if not _foreign_schema_current(connection, existing):
                # Prior derived tables constrained languages to a fixed
                # enum. Recreate only that graph group under the write
                # lock; source files, text rows and Python remain intact.
                for table in ("foreign_imports", "foreign_symbols", "foreign_modules"):
                    connection.execute(f"DROP TABLE IF EXISTS {table}")
                existing -= _FOREIGN_GRAPH_TABLES
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(entries)")}
            if "pinned" not in columns:
                # Additive migration for pre-v2 indexes; existing rows keep
                # their text and default to unpinned until the next rebuild.
                connection.execute("ALTER TABLE entries ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
            fingerprint_missing = False
            for table, fields in _FINGERPRINT_COLUMNS.items():
                columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                for field, definition in fields.items():
                    if field not in columns:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {field} {definition}")
                        fingerprint_missing = True
            # Preserve previously detected direct drift even when upgrading
            # from the old file-digest-only representation.
            connection.execute("UPDATE card_anchors SET review_pending = 1 WHERE state = 'changed'")
            base_missing = not _DATA_TABLES <= existing
            python_missing = not _PYTHON_GRAPH_TABLES <= existing
            foreign_missing = not _FOREIGN_GRAPH_TABLES <= existing
            evidence_missing = "card_evidence" not in existing
            if base_missing or python_missing:
                # Graph rows are derived too. Adding graph support to a
                # legacy index must not erase its still-usable text rows.
                # Invalidate the fingerprint so the next refresh populates
                # the new or incomplete graph from the same source data.
                connection.execute("DELETE FROM python_imports")
                connection.execute("DELETE FROM python_symbols")
                connection.execute("DELETE FROM python_modules")
            if base_missing or foreign_missing:
                # Missing new/foreign tables must not invalidate valid
                # text or Python rows. Rebuild only this derived graph.
                connection.execute("DELETE FROM foreign_imports")
                connection.execute("DELETE FROM foreign_symbols")
                connection.execute("DELETE FROM foreign_modules")
            if base_missing or python_missing or foreign_missing or evidence_missing or fingerprint_missing or not base_current:
                connection.execute("DELETE FROM index_metadata WHERE key = 'build_fingerprint'")
            if base_missing:
                # Partial derived state can contain stale digests and
                # orphaned FTS rows. Rebuild it from the source of truth.
                connection.execute("DELETE FROM entries_fts")
                connection.execute("DELETE FROM entries")
                connection.execute("DELETE FROM files")
            for key, value in (("schema_version", _SCHEMA_VERSION),
                               ("foreign_schema_version", _FOREIGN_SCHEMA_VERSION)):
                connection.execute(
                    "INSERT INTO index_metadata(key,value) VALUES (?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
            connection.commit()

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("Use IndexStore as a context manager")
        return self._connection

    @contextmanager
    def _transaction(self, begin: str, *, writable: bool) -> Iterator[None]:
        connection = self.connection
        if connection.in_transaction:
            raise RuntimeError("Index transactions cannot be nested")
        if not writable:
            connection.execute("PRAGMA query_only = ON")
        try:
            connection.execute(begin)
            self._writer = writable
            try:
                yield
                connection.commit()
            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                raise
        finally:
            self._writer = False
            if not writable:
                connection.execute("PRAGMA query_only = OFF")

    def transaction(self):
        """Begin an explicit, atomic writer transaction."""
        return self._transaction("BEGIN IMMEDIATE", writable=True)

    def snapshot(self):
        """Read multiple queries against one consistent, deferred snapshot."""
        return self._transaction("BEGIN", writable=False)

    def _require_transaction(self) -> None:
        if not self._writer or not self.connection.in_transaction:
            raise RuntimeError("Index mutations require an explicit writer transaction")

    def fingerprint(self) -> str | None:
        row = self.connection.execute(
            "SELECT value FROM index_metadata WHERE key = 'build_fingerprint'"
        ).fetchone()
        return row[0] if row is not None else None

    def set_fingerprint(self, value: str) -> None:
        self._require_transaction()
        self.connection.execute(
            "INSERT INTO index_metadata(key, value) VALUES ('build_fingerprint', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (value,),
        )

    def file_digest(self, rel: str) -> str | None:
        row = self.connection.execute("SELECT sha256 FROM files WHERE path = ?", (rel,)).fetchone()
        return row[0] if row is not None else None

    def indexed_paths(self) -> set[str]:
        return {row[0] for row in self.connection.execute("SELECT path FROM files")}

    def source_revision(self) -> str:
        """Stable fingerprint of the source index and its build policy."""
        digest = hashlib.sha256((self.fingerprint() or "").encode("utf-8") + b"\0")
        for row in self.connection.execute("SELECT path,sha256 FROM files ORDER BY path"):
            digest.update(row["path"].encode("utf-8") + b"\0" + row["sha256"].encode("ascii") + b"\0")
        return digest.hexdigest()

    def replace_file(self, rel: str, digest: str, entries: Iterable[Entry]) -> None:
        self._require_transaction()
        entries = list(entries)
        if any(entry.path != rel for entry in entries):
            raise ValueError("Entry paths must match the indexed file")
        self.delete_file(rel)
        for entry in entries:
            cursor = self.connection.execute(
                "INSERT INTO entries(path,kind,status,title,summary,scope,content,start_line,end_line,pinned) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (entry.path, entry.kind, entry.status, entry.title, entry.summary,
                 entry.scope, entry.content, entry.start_line, entry.end_line, int(entry.pinned)),
            )
            self.connection.execute(
                "INSERT INTO entries_fts(rowid,title,summary,path,content) VALUES (?,?,?,?,?)",
                (cursor.lastrowid, entry.title, entry.summary, entry.path, entry.content),
            )
        self.connection.execute("INSERT INTO files(path,sha256) VALUES (?,?)", (rel, digest))

    def delete_file(self, rel: str) -> bool:
        """Delete derived rows only; return whether a file record existed."""
        self._require_transaction()
        connection = self.connection
        self._delete_structure(rel)
        self._delete_foreign_structure(rel)
        connection.execute("DELETE FROM entries_fts WHERE rowid IN (SELECT id FROM entries WHERE path = ?)",
                           (rel,))
        connection.execute("DELETE FROM entries WHERE path = ?", (rel,))
        connection.execute("DELETE FROM card_usage WHERE path = ?", (rel,))
        # card_anchors rows are reconciled by refresh_card_anchors(), which
        # must still see a changed card's previous digests to keep stale
        # states sticky across edits; orphaned cards are removed there.
        return connection.execute("DELETE FROM files WHERE path = ?", (rel,)).rowcount > 0

    def count_entries(self) -> int:
        return self.connection.execute("SELECT count(*) FROM entries").fetchone()[0]

    def _delete_structure(self, rel: str) -> None:
        # The dependent rows are covered by foreign keys as well; deleting
        # explicitly keeps the recovery and ordinary replacement path aligned.
        self.connection.execute("DELETE FROM python_imports WHERE path = ?", (rel,))
        self.connection.execute("DELETE FROM python_symbols WHERE path = ?", (rel,))
        self.connection.execute("DELETE FROM python_modules WHERE path = ?", (rel,))

    def replace_structure(self, rel: str, structure: PythonStructure | None) -> None:
        """Replace a file's derived AST records after its text rows are written."""
        self._require_transaction()
        if structure is None:
            self._delete_structure(rel)
            return
        module = structure.module
        if (module.path != rel or any(symbol.path != rel for symbol in structure.symbols)
                or any(ref.path != rel for ref in structure.imports)):
            raise ValueError("Python structure paths must match the indexed file")
        if self.file_digest(rel) is None:
            raise ValueError("Index the source file before its Python structure")
        self._delete_structure(rel)
        self.connection.execute(
            "INSERT INTO python_modules(path,module,is_package,parse_error) VALUES (?,?,?,?)",
            (module.path, module.module, int(module.is_package), module.parse_error),
        )
        self.connection.executemany(
            "INSERT INTO python_symbols(path,name,qualified_name,kind,start_line,end_line,fingerprint,fingerprint_kind,declaration_start_line) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ((symbol.path, symbol.name, symbol.qualified_name, symbol.kind,
              symbol.start_line, symbol.end_line, symbol.fingerprint, symbol.fingerprint_kind, symbol.declaration_start_line)
             for symbol in structure.symbols),
        )
        self.connection.executemany(
            "INSERT INTO python_imports(path,line,module,name,level,alias,kind) VALUES (?,?,?,?,?,?,?)",
            ((ref.path, ref.line, ref.module, ref.name, ref.level, ref.alias, ref.kind)
             for ref in structure.imports),
        )

    def python_modules(self) -> list[PythonModule]:
        return [PythonModule(row["path"], row["module"], bool(row["is_package"]), row["parse_error"])
                for row in self.connection.execute("SELECT * FROM python_modules ORDER BY path")]

    def python_symbols(self) -> Iterator[Symbol]:
        for row in self.connection.execute(
            "SELECT * FROM python_symbols ORDER BY path, start_line, end_line, qualified_name, kind, id"
        ):
            yield Symbol(row["path"], row["name"], row["qualified_name"], row["kind"],
                         row["start_line"], row["end_line"], fingerprint=row["fingerprint"],
                         fingerprint_kind=row["fingerprint_kind"], declaration_start_line=row["declaration_start_line"])

    def python_imports(self, path: str | None = None) -> Iterator[ImportRef]:
        sql = "SELECT * FROM python_imports"
        params = ()
        if path is not None:
            sql += " WHERE path = ?"
            params = (path,)
        sql += " ORDER BY path, line, module, level, name, alias, kind, id"
        for row in self.connection.execute(sql, params):
            yield ImportRef(row["path"], row["line"], row["module"], row["name"], row["level"],
                            row["alias"], row["kind"])

    def _delete_foreign_structure(self, rel: str) -> None:
        self.connection.execute("DELETE FROM foreign_imports WHERE path = ?", (rel,))
        self.connection.execute("DELETE FROM foreign_symbols WHERE path = ?", (rel,))
        self.connection.execute("DELETE FROM foreign_modules WHERE path = ?", (rel,))

    def replace_foreign_structure(self, rel: str, structure: ForeignStructure | None) -> None:
        """Replace a non-Python file's derived structure after its text rows."""
        self._require_transaction()
        if structure is None:
            self._delete_foreign_structure(rel)
            return
        module = structure.module
        if (module.language not in STRUCTURE_LANGUAGES[1:] or module.path != rel
                or any(symbol.path != rel or symbol.language != module.language
                       for symbol in structure.symbols)
                or any(ref.path != rel or ref.language != module.language
                       for ref in structure.imports)):
            raise ValueError("Foreign structure paths and languages must match the indexed file")
        if self.file_digest(rel) is None:
            raise ValueError("Index the source file before its foreign structure")
        self._delete_foreign_structure(rel)
        self.connection.execute(
            "INSERT INTO foreign_modules(path,language,module,parse_error,parser_available) "
            "VALUES (?,?,?,?,?)",
            (module.path, module.language, module.module, module.parse_error, int(module.parser_available)),
        )
        self.connection.executemany(
            "INSERT INTO foreign_symbols(path,name,qualified_name,kind,start_line,end_line,language,fingerprint,fingerprint_kind,declaration_start_line) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ((symbol.path, symbol.name, symbol.qualified_name, symbol.kind,
              symbol.start_line, symbol.end_line, symbol.language, symbol.fingerprint, symbol.fingerprint_kind, symbol.declaration_start_line)
             for symbol in structure.symbols),
        )
        self.connection.executemany(
            "INSERT INTO foreign_imports(path,line,module,name,level,alias,kind,language) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ((ref.path, ref.line, ref.module, ref.name, ref.level, ref.alias, ref.kind, ref.language)
             for ref in structure.imports),
        )

    def foreign_modules(self) -> list[ForeignModule]:
        return [ForeignModule(row["path"], row["language"], row["module"], row["parse_error"],
                              bool(row["parser_available"]))
                for row in self.connection.execute("SELECT * FROM foreign_modules ORDER BY path")]

    def foreign_symbols(self) -> Iterator[Symbol]:
        for row in self.connection.execute(
            "SELECT * FROM foreign_symbols ORDER BY path, start_line, end_line, qualified_name, kind, id"
        ):
            yield Symbol(row["path"], row["name"], row["qualified_name"], row["kind"],
                         row["start_line"], row["end_line"], row["language"], row["fingerprint"], row["fingerprint_kind"],
                         row["declaration_start_line"])

    def foreign_imports(self, path: str | None = None) -> Iterator[ImportRef]:
        sql = "SELECT * FROM foreign_imports"
        params = ()
        if path is not None:
            sql += " WHERE path = ?"
            params = (path,)
        sql += " ORDER BY path, line, module, level, name, alias, kind, id"
        for row in self.connection.execute(sql, params):
            yield ImportRef(row["path"], row["line"], row["module"], row["name"], row["level"],
                            row["alias"], row["kind"], row["language"])

    def graph_counts(self) -> dict:
        python_counts = {
            "python_modules": self.connection.execute("SELECT count(*) FROM python_modules").fetchone()[0],
            "python_symbols": self.connection.execute("SELECT count(*) FROM python_symbols").fetchone()[0],
            "python_imports": self.connection.execute("SELECT count(*) FROM python_imports").fetchone()[0],
            "python_parse_errors": self.connection.execute(
                "SELECT count(*) FROM python_modules WHERE parse_error <> ''"
            ).fetchone()[0],
        }
        def empty_counts() -> dict:
            return {"files": 0, "symbols": 0, "imports": 0,
                    "parse_errors": 0, "unavailable_files": 0}

        def bucket_for(language: str) -> dict:
            # Legacy or manually edited rows may carry an unknown language;
            # report them instead of raising KeyError during a refresh.
            return languages.setdefault(language, empty_counts())

        languages = {language: empty_counts() for language in STRUCTURE_LANGUAGES}
        languages["python"].update(files=python_counts["python_modules"],
                                   symbols=python_counts["python_symbols"],
                                   imports=python_counts["python_imports"],
                                   parse_errors=python_counts["python_parse_errors"])
        for row in self.connection.execute(
            "SELECT language,count(*) AS files,"
            "sum(CASE WHEN parser_available = 1 AND parse_error <> '' THEN 1 ELSE 0 END) AS parse_errors,"
            "sum(CASE WHEN parser_available = 0 THEN 1 ELSE 0 END) AS unavailable_files "
            "FROM foreign_modules GROUP BY language"
        ):
            bucket_for(row["language"]).update(files=row["files"], parse_errors=row["parse_errors"],
                                               unavailable_files=row["unavailable_files"])
        for table, key in (("foreign_symbols", "symbols"), ("foreign_imports", "imports")):
            for row in self.connection.execute(f"SELECT language,count(*) AS total FROM {table} GROUP BY language"):
                bucket_for(row["language"])[key] = row["total"]
        foreign = [counts for language, counts in languages.items() if language != "python"]
        return {
            **python_counts,
            "foreign_modules": sum(counts["files"] for counts in foreign),
            "foreign_symbols": sum(counts["symbols"] for counts in foreign),
            "foreign_imports": sum(counts["imports"] for counts in foreign),
            "foreign_parse_errors": sum(counts["parse_errors"] for counts in foreign),
            "foreign_unavailable_files": sum(counts["unavailable_files"] for counts in foreign),
            "language_counts": languages,
        }

    def active_rules(self) -> list[Entry]:
        return [_entry(row) for row in self.connection.execute(
            "SELECT * FROM entries WHERE kind = 'rule' AND status = 'active' "
            "ORDER BY path, start_line, id"
        )]

    def active_entries_for_path(self, path: str) -> Iterator[Entry]:
        """Read exact-path chunks independently of the global FTS window."""
        for row in self.connection.execute(
            "SELECT * FROM entries WHERE path = ? AND status = 'active' ORDER BY start_line, id", (path,)
        ):
            yield _entry(row)

    def active_entries_for_range(self, path: str, start: int, end: int) -> Iterator[Entry]:
        """Read indexed code chunks overlapping an inclusive lexical range."""
        for row in self.connection.execute(
            "SELECT * FROM entries WHERE path = ? AND status = 'active' AND kind = 'code' "
            "AND start_line <= ? AND end_line >= ? ORDER BY start_line, id", (path, end, start)
        ):
            yield _entry(row)

    def lookup_symbols(self, name: str, *, qualified: bool = False, path: str = "",
                       preferred_path: str = "", case_sensitive: bool = True, limit: int = 17,
                       start_line: int | None = None) -> list[Symbol]:
        """Find bounded exact lexical matches, optionally restricted to a file."""
        field = "qualified_name" if qualified else "name"
        predicate = field + " = ?" if case_sensitive else f"lower({field}) = lower(?)"
        params: list = [name]
        if path:
            predicate += " AND path = ?"
            params.append(path)
        if start_line is not None:
            predicate += " AND start_line = ?"
            params.append(start_line)
        rows = self.connection.execute(
            "SELECT * FROM (SELECT path,name,qualified_name,kind,start_line,end_line,'python' AS language,"
            "fingerprint,fingerprint_kind,declaration_start_line FROM python_symbols UNION ALL "
            "SELECT path,name,qualified_name,kind,start_line,end_line,language,fingerprint,fingerprint_kind,declaration_start_line "
            "FROM foreign_symbols) WHERE " + predicate +
            " ORDER BY CASE WHEN path = ? THEN 0 ELSE 1 END,path,start_line,end_line,qualified_name,kind LIMIT ?",
            (*params, preferred_path, limit),
        )
        return [Symbol(**dict(row)) for row in rows]

    def symbols_for_path(self, path: str, *, limit: int = 512) -> list[Symbol]:
        """Bound lexical definitions in one candidate file, independent of FTS."""
        rows = self.connection.execute(
            "SELECT * FROM (SELECT path,name,qualified_name,kind,start_line,end_line,'python' AS language,"
            "fingerprint,fingerprint_kind,declaration_start_line FROM python_symbols WHERE path = ? UNION ALL "
            "SELECT path,name,qualified_name,kind,start_line,end_line,language,fingerprint,fingerprint_kind,declaration_start_line "
            "FROM foreign_symbols WHERE path = ?) ORDER BY start_line,end_line,qualified_name,kind LIMIT ?",
            (path, path, limit),
        )
        return [Symbol(**dict(row)) for row in rows]

    def symbol_locations(self, names: list[str], *, limit: int = 256) -> list[dict]:
        """Bound exact lexical-name seeds, not inferred semantic references."""
        names = sorted({name.lower() for name in names if name})[:128]
        if not names or limit <= 0:
            return []
        placeholders = ",".join("?" for _ in names)
        return [dict(row) for row in self.connection.execute(
            f"SELECT path,name,qualified_name,start_line FROM ("
            "SELECT path,name,qualified_name,start_line FROM python_symbols UNION ALL "
            "SELECT path,name,qualified_name,start_line FROM foreign_symbols) "
            f"WHERE lower(name) IN ({placeholders}) OR lower(qualified_name) IN ({placeholders}) "
            "ORDER BY path,start_line,qualified_name LIMIT ?", (*names, *names, limit)
        )]

    def candidates(self, terms: list[str], literal: str, *, kind: str = "",
                   include_drafts: bool = False, window: int = 5000) -> Iterator[tuple[Entry, float]]:
        """Stream matching entries and raw FTS ranks within a bounded window.

        FTS candidates are rank-ordered and capped at ``window`` rows (0
        disables the cap) before Python-side scope filtering and scoring.
        Governance rule retrieval uses active_rules() and is never windowed.
        The retrieval layer decides scope eligibility and final scoring.
        Filtering kind and state here prevents irrelevant rows from consuming
        the downstream result limit.
        """
        if terms:
            expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
            sql = ("SELECT e.*, bm25(entries_fts) AS rank FROM entries_fts "
                   "JOIN entries e ON e.id = entries_fts.rowid WHERE entries_fts MATCH ?")
            params = [expression]
        else:
            needle = literal.lower()
            sql = ("SELECT e.*, 0.0 AS rank FROM entries e WHERE ("
                   "instr(lower(e.title), ?) > 0 OR instr(lower(e.summary), ?) > 0 OR "
                   "instr(lower(e.path), ?) > 0 OR instr(lower(e.content), ?) > 0)")
            params = [needle] * 4
        if not include_drafts:
            sql += " AND e.status = 'active'"
        if kind:
            sql += " AND e.kind = ?"
            params.append(kind)
        sql += " ORDER BY rank, e.path, e.start_line, e.id"
        if terms and window > 0:
            sql += " LIMIT ?"
            params.append(window)
        for row in self.connection.execute(sql, params):
            yield _entry(row), float(row["rank"])

    def optimize_fts(self) -> None:
        """Merge the FTS index after a refresh that changed rows."""
        self._require_transaction()
        self.connection.execute("INSERT INTO entries_fts(entries_fts) VALUES('optimize')")

    def vacuum(self) -> None:
        """Reclaim free pages; explicit maintenance outside any transaction."""
        if self.connection.in_transaction:
            raise RuntimeError("VACUUM cannot run inside a transaction")
        self.connection.execute("VACUUM")

    def refresh_card_anchors(self, changed_specs: dict[str, list[tuple[str, str]]]) -> list[str]:
        """Re-verify knowledge anchors against versioned lexical fingerprints.

        A drifted target keeps its recorded digest and stays ``changed`` until
        a human acknowledges the card (``ckb doctor --ack``); missing targets
        are recomputed every refresh. Card status is never downgraded here.
        """
        self._require_transaction()
        connection = self.connection
        existing: dict[str, dict[tuple[str, str], tuple[str, str, str, bool]]] = {}
        for row in connection.execute(
            "SELECT card_path, anchor_path, symbol, sha256, state, basis, review_pending FROM card_anchors"
        ):
            existing.setdefault(row["card_path"], {})[(row["anchor_path"], row["symbol"])] = (
                row["sha256"], row["basis"], row["state"], bool(row["review_pending"]) or row["state"] == "changed")
        indexed_cards = {row[0] for row in connection.execute(
            "SELECT path FROM files WHERE path GLOB '.ckb/knowledge/*'")}
        for card in sorted(set(existing) - indexed_cards):
            connection.execute("DELETE FROM card_anchors WHERE card_path = ?", (card,))
            del existing[card]
        for card, specs in changed_specs.items():
            previous = existing.get(card, {})
            connection.execute("DELETE FROM card_anchors WHERE card_path = ?", (card,))
            existing[card] = {key: previous.get(key, ("", "", "", False)) for key in dict.fromkeys(specs)}
        warnings: list[str] = []
        dependencies = {(row["card_path"], row["target_path"]) for row in connection.execute(
            "SELECT card_path, target_path FROM card_evidence WHERE relation = 'depends_on'")}
        active_cards = {row[0] for row in connection.execute(
            "SELECT path FROM entries WHERE path GLOB '.ckb/knowledge/*' AND status = 'active'")}
        directly_stale: set[str] = set()
        for card, anchors in sorted(existing.items()):
            connection.execute("DELETE FROM card_anchors WHERE card_path = ?", (card,))
            rows = []
            for (anchor_path, symbol), (recorded, basis, previous_state, pending) in sorted(anchors.items()):
                file_row = connection.execute(
                    "SELECT sha256 FROM files WHERE path = ?", (anchor_path,)).fetchone()
                current_digest, current_basis = "", ""
                if file_row is None:
                    state = "missing_file"
                else:
                    file_digest = file_row[0]
                    current_digest, current_basis = file_digest, FILE_FINGERPRINT
                    state = "ok"
                    if (card, anchor_path) in dependencies and anchor_path not in active_cards:
                        state = "inactive_card"
                    if symbol:
                        matches = connection.execute(
                            "SELECT fingerprint,fingerprint_kind FROM python_symbols WHERE path = ? AND qualified_name = ? "
                            "UNION ALL SELECT fingerprint,fingerprint_kind FROM foreign_symbols "
                            "WHERE path = ? AND qualified_name = ? LIMIT 2",
                            (anchor_path, symbol, anchor_path, symbol)).fetchall()
                        if len(matches) > 1:
                            state = "ambiguous_symbol"
                        elif not matches:
                            python = connection.execute("SELECT parse_error FROM python_modules WHERE path = ?",
                                                        (anchor_path,)).fetchone()
                            foreign = connection.execute(
                                "SELECT parse_error,parser_available FROM foreign_modules WHERE path = ?",
                                (anchor_path,)).fetchone()
                            unavailable = ((not python and not foreign) or (python and python["parse_error"]) or
                                           (foreign and (foreign["parse_error"] or not foreign["parser_available"])))
                            state = "unavailable_symbol" if unavailable else "missing_symbol"
                        elif matches[0]["fingerprint"] and matches[0]["fingerprint_kind"]:
                            current_digest = matches[0]["fingerprint"]
                            current_basis = matches[0]["fingerprint_kind"]
                    if state == "ok":
                        if not recorded and not pending:
                            recorded, basis = current_digest, current_basis
                        elif (symbol and basis == FILE_FINGERPRINT and current_basis != FILE_FINGERPRINT
                              and recorded == file_digest and not pending and previous_state in {"ok", "dependency_stale"}):
                            # Legacy file baseline can migrate only when the
                            # entire previously reviewed file is unchanged.
                            recorded, basis = current_digest, current_basis
                        elif recorded != current_digest or basis != current_basis:
                            pending = True
                        if pending:
                            state = "changed"
                    else:
                        # Never replace reviewed evidence with an unresolved,
                        # ambiguous or inactive target. Preserve pending drift.
                        current_digest, current_basis = "", ""
                rows.append((card, anchor_path, symbol, recorded, state, basis,
                             current_basis, current_digest, int(pending)))
                if state != "ok":
                    directly_stale.add(card)
                    label = anchor_path + (f":{symbol}" if symbol else "")
                    warnings.append(f"{card}: knowledge anchor {label} is {state}; "
                                    "review the card, then run ckb doctor --ack")
            connection.executemany(
                "INSERT INTO card_anchors(card_path,anchor_path,symbol,sha256,state,basis,current_basis,current_sha256,review_pending) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                rows)
        # Propagate review hints along declared knowledge dependencies. These
        # derived hints clear after the upstream evidence is reviewed; direct
        # digest drift still requires its own explicit acknowledgement.
        reverse: dict[str, set[str]] = {}
        for card, target in dependencies:
            if card in active_cards and target in active_cards:
                reverse.setdefault(target, set()).add(card)
        stale = set(directly_stale)
        frontier = list(sorted(stale))
        while frontier:
            target = frontier.pop()
            for dependent in sorted(reverse.get(target, ())):
                if dependent not in stale:
                    stale.add(dependent)
                    frontier.append(dependent)
        for card, target in sorted(dependencies):
            if card not in active_cards or target not in active_cards or target not in stale:
                continue
            cursor = connection.execute(
                "UPDATE card_anchors SET state = 'dependency_stale' "
                "WHERE card_path = ? AND anchor_path = ? AND symbol = '' AND state = 'ok'", (card, target))
            if cursor.rowcount:
                warnings.append(f"{card}: knowledge dependency {target} requires upstream review (dependency_stale)")
        return warnings

    def replace_card_evidence(self, card: str, specs: Iterable[tuple[str, str, str, int, str]]) -> None:
        self._require_transaction()
        self.connection.execute("DELETE FROM card_evidence WHERE card_path = ?", (card,))
        self.connection.executemany(
            "INSERT INTO card_evidence(card_path,relation,target_path,symbol,source_line,detail) VALUES (?,?,?,?,?,?)",
            ((card, *spec) for spec in specs))

    def card_evidence_rows(self) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT card_path,relation,target_path,symbol,source_line,detail FROM card_evidence "
            "ORDER BY card_path,relation,target_path,symbol")]

    def acknowledge_card(self, card: str) -> bool:
        """Mark a card's anchors human-reviewed; re-verified on next refresh."""
        self._require_transaction()
        cursor = self.connection.execute(
            "UPDATE card_anchors SET sha256 = '', basis = '', current_basis = '', current_sha256 = '', "
            "review_pending = 0, state = 'pending_refresh' WHERE card_path = ?", (card,))
        return cursor.rowcount > 0

    def note_card_usage(self, paths: Iterable[str]) -> None:
        """Count task-level card citations locally (asset-catalog usage)."""
        self._require_transaction()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        for path in dict.fromkeys(paths):
            self.connection.execute(
                "INSERT INTO card_usage(path, hits, last_used) VALUES (?, 1, ?) "
                "ON CONFLICT(path) DO UPDATE SET hits = hits + 1, last_used = excluded.last_used",
                (path, stamp))

    def card_entries(self) -> list[Entry]:
        return [_entry(row) for row in self.connection.execute(
            "SELECT * FROM entries WHERE path GLOB '.ckb/knowledge/*' ORDER BY path, start_line, id")]

    def anchor_rows(self) -> list[dict]:
        return [{**dict(row), "review_pending": bool(row["review_pending"])} for row in self.connection.execute(
            "SELECT card_path, anchor_path, symbol, sha256, state, basis, current_basis, current_sha256, review_pending FROM card_anchors "
            "ORDER BY card_path, anchor_path, symbol")]

    def usage_rows(self) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT path, hits, last_used FROM card_usage ORDER BY hits DESC, path")]
