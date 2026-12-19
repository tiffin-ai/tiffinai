"""Local SQLite index: chunks and git history, searched with FTS5 (BM25)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .chunk import Chunk
from .profiling import ON as PROFILING
from .profiling import count, step
from .text import fts_query

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS chunks (id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(id UNINDEXED, description, tags, body);
CREATE TABLE IF NOT EXISTS commits (
    hash TEXT PRIMARY KEY, ts INTEGER NOT NULL, subject TEXT NOT NULL, files TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS commits_fts USING fts5(hash UNINDEXED, subject, body, paths);
CREATE TABLE IF NOT EXISTS file_freq (path TEXT PRIMARY KEY, n INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS cochange (
    a TEXT NOT NULL, b TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY (a, b)
);
"""

SCHEMA_VERSION = 1  # raise it when SCHEMA changes, so that indexes made before get the change


@dataclass
class CommitHit:
    hash: str
    ts: int
    subject: str
    files: list[str]
    score: float  # higher is more similar
    text: str = ""  # message and paths, as searched


class Index:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        count("sqlite open")
        with step("sqlite open"):
            self.db = sqlite3.connect(path)
        if PROFILING:
            self.db.set_trace_callback(lambda sql: count("sqlite " + sql.lstrip().split(None, 1)[0].lower()) if sql.strip() else None)
        try:
            with step("sqlite schema"):
                # Each hook opens the index: one cheap read tells it the tables are there already.
                if self.db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                    self.db.executescript(SCHEMA + f"PRAGMA user_version = {SCHEMA_VERSION};")
        except Exception:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Index":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- meta -------------------------------------------------------------
    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
        self.db.commit()

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    # --- chunks -----------------------------------------------------------
    def replace_chunks(self, chunks: list[Chunk], meta: dict[str, str] | None = None) -> None:
        with self.db:
            self.db.execute("DELETE FROM chunks")
            self.db.execute("DELETE FROM chunks_fts")
            for c in chunks:
                self.db.execute("INSERT INTO chunks VALUES (?, ?)", (c.id, json.dumps(c.to_dict())))
                self.db.execute(
                    "INSERT INTO chunks_fts VALUES (?, ?, ?, ?)",
                    (c.id, c.description, " ".join(c.tags), c.body + "\n" + c.why),
                )
            if meta:
                self.db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", meta.items())

    def all_chunks(self) -> list[Chunk]:
        rows = self.db.execute("SELECT data FROM chunks ORDER BY id").fetchall()
        return [Chunk.from_dict(json.loads(r[0])) for r in rows]

    def get_chunk(self, chunk_id: str) -> Chunk | None:
        row = self.db.execute("SELECT data FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
        return Chunk.from_dict(json.loads(row[0])) if row else None

    def search_chunks(self, text: str, k: int = 20) -> list[tuple[str, float]]:
        query = fts_query(text)
        if not query:
            return []
        rows = self.db.execute(
            "SELECT id, bm25(chunks_fts, 0.0, 3.0, 2.0, 1.0) AS s FROM chunks_fts "
            "WHERE chunks_fts MATCH ? ORDER BY s LIMIT ?",
            (query, k),
        ).fetchall()
        return [(r[0], -float(r[1])) for r in rows]

    # --- git history --------------------------------------------------------
    def replace_history(self, commits: list[dict], cochange: dict[tuple[str, str], int]) -> None:
        with self.db:
            self.db.execute("DELETE FROM commits")
            self.db.execute("DELETE FROM commits_fts")
            self.db.execute("DELETE FROM cochange")
            self.db.execute("DELETE FROM file_freq")
            freq: dict[str, int] = {}
            for c in commits:
                for f in set(c["files"]):
                    freq[f] = freq.get(f, 0) + 1
            self.db.executemany("INSERT INTO file_freq VALUES (?, ?)", list(freq.items()))
            for c in commits:
                self.db.execute(
                    "INSERT OR REPLACE INTO commits VALUES (?, ?, ?, ?)",
                    (c["hash"], c["ts"], c["subject"], json.dumps(c["files"])),
                )
                self.db.execute(
                    "INSERT INTO commits_fts VALUES (?, ?, ?, ?)",
                    (c["hash"], c["subject"], c["body"], " ".join(c["files"]).replace("/", " ")),
                )
            self.db.executemany(
                "INSERT INTO cochange VALUES (?, ?, ?)", [(a, b, n) for (a, b), n in cochange.items()]
            )

    def add_history(self, commits: list[dict]) -> None:
        """Add new commits (already-known ones are skipped). Call replace_stats afterwards."""
        with self.db:
            for c in commits:
                if self.db.execute("SELECT 1 FROM commits WHERE hash = ?", (c["hash"],)).fetchone():
                    continue
                self.db.execute(
                    "INSERT INTO commits VALUES (?, ?, ?, ?)",
                    (c["hash"], c["ts"], c["subject"], json.dumps(c["files"])),
                )
                self.db.execute(
                    "INSERT INTO commits_fts VALUES (?, ?, ?, ?)",
                    (c["hash"], c["subject"], c["body"], " ".join(c["files"]).replace("/", " ")),
                )

    def commits_with(self, path: str, before_ts: int | None = None) -> list[tuple[int, list[str]]]:
        """(time, files) of every learned commit that changed ``path``."""
        sql = "SELECT ts, files FROM commits WHERE instr(files, ?) > 0"
        params: list[str | int] = [json.dumps(path)]
        if before_ts is not None:
            sql += " AND ts < ?"
            params.append(before_ts)
        rows = ((int(ts), json.loads(files)) for ts, files in self.db.execute(sql, params))
        return [(ts, files) for ts, files in rows if path in files]

    def commit_files(self) -> list[list[str]]:
        return [json.loads(r[0]) for r in self.db.execute("SELECT files FROM commits")]

    def replace_stats(self, freq: dict[str, int], cochange: dict[tuple[str, str], int]) -> None:
        """Replace how often each file changed and which files change together."""
        with self.db:
            self.db.execute("DELETE FROM file_freq")
            self.db.execute("DELETE FROM cochange")
            self.db.executemany("INSERT INTO file_freq VALUES (?, ?)", list(freq.items()))
            self.db.executemany(
                "INSERT INTO cochange VALUES (?, ?, ?)", [(a, b, n) for (a, b), n in cochange.items()]
            )

    def commit_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM commits").fetchone()[0]

    def search_commits(self, text: str, k: int = 30, before_ts: int | None = None) -> list[CommitHit]:
        query = fts_query(text)
        if not query:
            return []
        sql = (
            "SELECT c.hash, c.ts, c.subject, c.files, bm25(commits_fts, 0.0, 3.0, 1.0, 1.5) AS s, "
            "commits_fts.body, commits_fts.paths "
            "FROM commits_fts JOIN commits c ON c.hash = commits_fts.hash "
            "WHERE commits_fts MATCH ?"
        )
        params: list = [query]
        if before_ts is not None:
            sql += " AND c.ts < ?"
            params.append(before_ts)
        sql += " ORDER BY s LIMIT ?"
        params.append(k)
        rows = self.db.execute(sql, params).fetchall()
        return [
            CommitHit(r[0], int(r[1]), r[2], json.loads(r[3]), -float(r[4]), f"{r[2]}\n{r[5]}\n{r[6]}")
            for r in rows
        ]

    def file_frequencies(self) -> dict[str, int]:
        return {r[0]: int(r[1]) for r in self.db.execute("SELECT path, n FROM file_freq")}

    def neighbours(self, path: str, k: int = 3, min_n: int = 2) -> list[tuple[str, int]]:
        rows = self.db.execute(
            "SELECT b, n FROM cochange WHERE a = ? AND n >= ? ORDER BY n DESC, b LIMIT ?",
            (path, min_n, k),
        ).fetchall()
        return [(r[0], int(r[1])) for r in rows]
