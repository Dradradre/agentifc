"""Trusted control plane. Events are immutable; a session points to its latest event."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path


class Denied(ValueError):
    """Policy or custody could not be established."""


@dataclass(frozen=True)
class Label:
    secret: bool = False
    untrusted: bool = False

    def join(self, other: Label) -> Label:
        return Label(self.secret or other.secret, self.untrusted or other.untrusted)

    def __str__(self):
        return f"{'SECRET' if self.secret else 'PUBLIC'}/{'UNTRUSTED' if self.untrusted else 'TRUSTED'}"


TOP = Label(True, True)
MAX_FILE = 8 * 1024 * 1024

GIT_HEADS = "CREATE TABLE git_heads(version TEXT PRIMARY KEY REFERENCES versions, ref BLOB)"

SUITE_KEYS = "CREATE TABLE suite_keys(digest TEXT PRIMARY KEY, board TEXT NOT NULL REFERENCES boards)"

SCHEMA = f"""
CREATE TABLE meta(version INTEGER NOT NULL);
INSERT INTO meta VALUES(4);
CREATE TABLE events(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL,
 secret INTEGER NOT NULL, untrusted INTEGER NOT NULL
);
CREATE TABLE parents(child TEXT REFERENCES events, parent TEXT REFERENCES events,
 PRIMARY KEY(child,parent));
CREATE TABLE contents(sha TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE versions(id TEXT PRIMARY KEY REFERENCES events, sha TEXT REFERENCES contents);
{GIT_HEADS};
CREATE TABLE sessions(id TEXT PRIMARY KEY, head TEXT NOT NULL REFERENCES events);
CREATE TABLE responses(provider TEXT NOT NULL, response TEXT NOT NULL, session TEXT NOT NULL REFERENCES sessions,
 event TEXT NOT NULL REFERENCES events, PRIMARY KEY(provider,response));
CREATE TABLE inherited(session TEXT REFERENCES sessions, provider TEXT, response TEXT, event TEXT REFERENCES events,
 PRIMARY KEY(session,provider,response));
CREATE TABLE sealed(session TEXT REFERENCES sessions, provider TEXT, digest TEXT, PRIMARY KEY(session,provider,digest));
CREATE TABLE workspaces(name TEXT PRIMARY KEY, version TEXT REFERENCES versions);
CREATE TABLE boards(name TEXT PRIMARY KEY, suite TEXT NOT NULL REFERENCES versions, recipient TEXT NOT NULL,
 family TEXT NOT NULL UNIQUE, suite_digest TEXT NOT NULL UNIQUE,
 slots INTEGER NOT NULL, start_ns INTEGER NOT NULL, interval_ns INTEGER NOT NULL, watermark_ns INTEGER NOT NULL,
 UNIQUE(suite));
{SUITE_KEYS};
CREATE TABLE votes(board TEXT REFERENCES boards, slot INTEGER, candidate TEXT NOT NULL REFERENCES versions,
 decision INTEGER, PRIMARY KEY(board,slot));
"""


class Store:
    def __init__(self, root: Path, *, create=False):
        self.root = root.resolve()
        db = self.root / "custody.sqlite3"
        if create:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.root.is_dir():
            raise Denied("vault missing; run agentifc init")
        owner = self.root.stat()
        if owner.st_uid != os.geteuid() or owner.st_mode & 0o022:
            raise Denied("vault directory must be owned by this account and writable only by its owner")
        if create:
            # Publish a completely initialized DB without replacing another creator's vault.
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".init-") as staging:
                with closing(sqlite3.connect(staging.name, isolation_level=None)) as connection:
                    connection.executescript("BEGIN IMMEDIATE;" + SCHEMA + "COMMIT;")
                try:
                    os.link(staging.name, db)
                except FileExistsError as exc:
                    raise Denied("vault already initialized") from exc
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        try:
            info = db.lstat()
        except FileNotFoundError as exc:
            raise Denied("vault missing; run agentifc init") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise Denied("vault database must be a private regular file owned by this account")
        self.db = sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=20, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA trusted_schema=OFF")
            with self.write():
                version = self.db.execute("SELECT version FROM meta").fetchone()
                if version is None or version[0] not in (1, 2, 3, 4):
                    raise Denied("unsupported vault format")
                if version[0] == 1:
                    self.db.execute("ALTER TABLE boards ADD COLUMN watermark_ns INTEGER NOT NULL DEFAULT 0")
                    self.db.execute("UPDATE boards SET watermark_ns=start_ns")
                if version[0] < 3:
                    self.db.execute(GIT_HEADS)
                if version[0] < 4:
                    self.db.execute(SUITE_KEYS)
                    for row in self.db.execute("SELECT name,suite FROM boards ORDER BY rowid"):
                        digest = suite_fingerprint(json.loads(self.data(row["suite"])))
                        self.db.execute(
                            "INSERT OR IGNORE INTO suite_keys VALUES(?,?)", (digest, row["name"])
                        )
                    self.db.execute("UPDATE meta SET version=4")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def write(self) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.rollback()
            raise

    def event_label(self, event: str) -> Label:
        row = self.db.execute("SELECT secret,untrusted FROM events WHERE id=?", (event,)).fetchone()
        if row is None:
            raise Denied("unknown event")
        return Label(bool(row[0]), bool(row[1]))

    def _event(self, kind: str, name: str, label: Label, parents=()) -> str:
        eid = uuid.uuid4().hex
        self.db.execute(
            "INSERT INTO events VALUES(?,?,?,?,?)", (eid, kind, name, label.secret, label.untrusted)
        )
        self.db.executemany("INSERT INTO parents VALUES(?,?)", ((eid, p) for p in set(parents)))
        return eid

    def _version(self, kind, name, data: bytes, label: Label, parents=()) -> str:
        if len(data) > MAX_FILE:
            raise Denied("artifact exceeds the 8 MiB limit")
        digest = hashlib.sha256(data).hexdigest()
        eid = self._event(kind, name, label, parents)
        self.db.execute("INSERT OR IGNORE INTO contents VALUES(?,?)", (digest, data))
        self.db.execute("INSERT INTO versions VALUES(?,?)", (eid, digest))
        return eid

    def ingest(self, name: str, data: bytes, label: Label) -> str:
        with self.write():
            return self._version("import", name, data, label)

    def data(self, version: str) -> bytes:
        row = self.db.execute(
            "SELECT data FROM versions JOIN contents USING(sha) WHERE id=?", (version,)
        ).fetchone()
        if row is None:
            raise Denied("unknown artifact version")
        return row[0]

    def public(self, version: str) -> bytes:
        if self.event_label(version).secret:
            raise Denied("SECRET artifact cannot leave through the public sink")
        return self.data(version)

    def head(self, session):
        row = self.db.execute("SELECT head FROM sessions WHERE id=?", (session,)).fetchone()
        if row is None:
            raise Denied("unknown local session")
        return row[0]

    def session(self, name: str, *, parent=None, opaque=False) -> str:
        with self.write():
            parents = [self.head(parent)] if parent else []
            label = TOP if opaque else Label()
            if parents:
                label = label.join(self.event_label(parents[0]))
            sid = uuid.uuid4().hex
            head = self._event("session", name, label, parents)
            self.db.execute("INSERT INTO sessions VALUES(?,?)", (sid, head))
            if parent:
                self.db.execute(
                    """INSERT INTO inherited SELECT ?,provider,response,event FROM responses WHERE session=?
                    UNION SELECT ?,provider,response,event FROM inherited WHERE session=?""",
                    (sid, parent, sid, parent),
                )
                self.db.execute(
                    "INSERT INTO sealed SELECT ?,provider,digest FROM sealed WHERE session=?", (sid, parent)
                )
            return sid

    def _advance(self, session, kind, name, inputs=(), extra=Label()):
        parents = [self.head(session), *inputs]
        label = extra
        for event in parents:
            label = label.join(self.event_label(event))
        head = self._event(kind, name, label, parents)
        self.db.execute("UPDATE sessions SET head=? WHERE id=?", (head, session))
        return head

    def observe(self, session, inputs, name="materialize"):
        with self.write():
            for version in inputs:
                if self.db.execute("SELECT 1 FROM versions WHERE id=?", (version,)).fetchone() is None:
                    raise Denied("input is not an artifact version")
            return self._advance(session, "read", name, inputs)

    def output(self, session, name, data):
        with self.write():
            head = self.head(session)
            return self._version("write", name, data, self.event_label(head), [head])

    def authorize_request(self, session, provider, previous=None, *, opaque=False):
        # Commit a missing ancestor's conservative label even if transmission is denied.
        with self.write():
            parents = []
            if previous:
                row = self.db.execute(
                    "SELECT session,event FROM responses WHERE provider=? AND response=?",
                    (provider, previous),
                ).fetchone()
                if row and row[0] != session:
                    row = self.db.execute(
                        "SELECT session,event FROM inherited WHERE session=? AND provider=? AND response=?",
                        (session, provider, previous),
                    ).fetchone()
                if row and row[0] == session:
                    parents.append(row[1])
                else:
                    opaque = True
            head = self._advance(session, "model-request", provider, parents, TOP if opaque else Label())
            restricted = self.event_label(head).secret
        if restricted:
            raise Denied("model egress denied by confidentiality or unknown ancestry")
        return head

    def remember(self, session, provider, response, head):
        with self.write():
            row = self.db.execute(
                "SELECT session,event FROM responses WHERE provider=? AND response=?", (provider, response)
            ).fetchone()
            if row and tuple(row) != (session, head):
                raise Denied("ambiguous provider response identifier")
            self.db.execute(
                "INSERT OR IGNORE INTO responses VALUES(?,?,?,?)", (provider, response, session, head)
            )

    def save_seal(self, session, provider, value):
        with self.write():
            self.db.execute(
                "INSERT OR IGNORE INTO sealed VALUES(?,?,?)",
                (session, provider, hashlib.sha256(value.encode()).hexdigest()),
            )

    def knows_seal(self, session, provider, value):
        return (
            self.db.execute(
                "SELECT 1 FROM sealed WHERE session=? AND provider=? AND digest=?",
                (session, provider, hashlib.sha256(value.encode()).hexdigest()),
            ).fetchone()
            is not None
        )

    def workspace(self, name, *, create=False, version=None):
        if version is not None and not create:
            raise Denied("initial bundle requires workspace creation")
        if create:
            with self.write():
                self.db.execute("INSERT INTO workspaces VALUES(?,?)", (name, version))
        row = self.db.execute("SELECT version FROM workspaces WHERE name=?", (name,)).fetchone()
        if row is None:
            raise Denied("unknown managed workspace")
        return row[0]

    def _replace_workspace(self, name, previous, version):
        return (
            self.db.execute(
                "UPDATE workspaces SET version=? WHERE name=? AND version IS ?", (version, name, previous)
            ).rowcount
            == 1
        )

    def advance_workspace(self, name, previous, version):
        with self.write():
            if not self._replace_workspace(name, previous, version):
                raise Denied(f"workspace advanced concurrently; unmerged bundle {version}")

    def trace(self, event):
        rows = self.db.execute(
            """
            WITH RECURSIVE ancestry(id) AS (
              VALUES(?) UNION SELECT p.parent FROM parents p JOIN ancestry a ON p.child=a.id)
            SELECT e.*, p.parent AS parent_id FROM events e JOIN ancestry USING(id)
            LEFT JOIN parents p ON p.child=e.id ORDER BY e.rowid, p.parent
        """,
            (event,),
        )
        result = []
        for row in rows:
            if not result or result[-1]["id"] != row["id"]:
                record = dict(row)
                del record["parent_id"]
                record["parents"] = []
                result.append(record)
            if row["parent_id"] is not None:
                result[-1]["parents"].append(row["parent_id"])
        if not result:
            raise Denied("unknown event")
        return result


def canonical(value) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=True).encode()


def suite_fingerprint(definition) -> str:
    """Independent cases are a conjunction. Reordering or repeating one preserves the predicate."""
    fields = {key: value for key, value in definition.items() if key != "cases"}
    digest = hashlib.sha256(canonical(fields))
    for case in sorted({canonical(case) for case in definition["cases"]}):
        digest.update(b"\x00")
        digest.update(case)
    return digest.hexdigest()
