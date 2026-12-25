"""A file-locked queue with crash-safe per-attempt claims and ordered receipts."""

import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from filelock import FileLock, Timeout

from akmw.contracts.errors import AKMWError
from akmw.infra.paths import within

from .prefix import PrefixIndex
from .spec import InvalidSource, digest, encode

SCHEMA = "akmw-screen-job/1"


def row_digest(index, name, task):
    return digest([index, name, task])


def read_result(row):
    item = json.loads(row["result"])
    if (
        digest(item) != row["hash"]
        or item["index"] != row["idx"]
        or item["certification_eligible"] is not False
    ):
        raise ValueError("Corrupt screen result")
    return item


def directory(root, out):
    path = root / out
    return within(root, path.relative_to(root).as_posix())


class Ledger:
    def __init__(self, path):
        self.path = path
        self.db = within(path, "screen.sqlite3")
        self.lock = FileLock(within(path, "owner.lock"), timeout=0, thread_local=False)

    @contextmanager
    def transaction(self, write=False, create=False):
        mode = "rwc" if create else ("rw" if write else "ro")
        with closing(
            sqlite3.connect(self.db.as_uri() + "?mode=" + mode, uri=True, timeout=30)
        ) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn

    def create(self, plans, validator, config):
        # Publish a complete queue. A bad generator or duplicate key consumes no job name.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            raise FileExistsError(self.path)
        with TemporaryDirectory(dir=self.path.parent, prefix=".screen-") as tmp:
            staged = Ledger(Path(tmp))
            info = staged._populate(plans, validator, config)
            self.path.mkdir()
            for folder in ("workers", "attempts"):
                (self.path / folder).mkdir()
            staged.db.rename(self.db)
            return info

    def _populate(self, plans, validator, config):
        with self.transaction(write=True, create=True) as db:
            db.execute(
                "CREATE TABLE job (info TEXT, hash TEXT, phase TEXT, stop INTEGER, note TEXT)"
            )
            db.execute("""CREATE TABLE tasks (
                idx INTEGER PRIMARY KEY, name TEXT UNIQUE, task TEXT, digest TEXT,
                state TEXT DEFAULT 'pending', failures INTEGER DEFAULT 0)""")
            db.execute("CREATE INDEX queued ON tasks(state,idx)")
            db.execute("""CREATE TABLE attempts (
                token TEXT PRIMARY KEY, idx INTEGER, slot INTEGER, worker TEXT,
                started REAL, finished REAL, state TEXT, error TEXT)""")
            db.execute("CREATE INDEX open_attempts ON attempts(state,idx)")
            db.execute("CREATE INDEX attempt_history ON attempts(idx)")
            db.execute("""CREATE TABLE receipts (
                serial INTEGER PRIMARY KEY, idx INTEGER UNIQUE, result TEXT, hash TEXT)""")
            hashes = hashlib.sha256()
            total = 0
            guards = False
            for idx, source in enumerate(plans):
                name = (
                    source.get("id", str(idx))
                    if isinstance(source, dict) and "plan" in source
                    else str(idx)
                )
                if not isinstance(name, str) or not name.strip() or len(name) > 256:
                    raise ValueError("Case id must be a nonempty string up to 256 characters")
                try:
                    if isinstance(source, InvalidSource):
                        task = {"invalid": source.reason}
                    else:
                        task = validator.prepare(idx, source)
                except AKMWError as error:
                    if error.code != "DATA_INCOMPLETE":
                        raise
                    task = {"invalid": str(error)[:1200], "source": source}
                except (ValueError, TypeError, KeyError, IndexError) as error:
                    task = {"invalid": str(error)[:1200], "source": source}
                try:
                    key = digest(task)
                except (ValueError, TypeError, RecursionError):
                    task = {"invalid": "Case is not finite JSON"}
                    key = digest(task)
                guards = guards or any(g["on"] != "frame" for g in task.get("stop_when", []))
                hashes.update(row_digest(idx, name, key).encode())
                try:
                    db.execute(
                        "INSERT INTO tasks (idx,name,task,digest) VALUES(?,?,?,?)",
                        (idx, name, encode(task), key),
                    )
                except sqlite3.IntegrityError as error:
                    raise ValueError(f"Duplicate screen case id: {name!r}") from error
                if "invalid" in task:
                    self._receipt(
                        db, dict(index=idx, id=name), dict(status="invalid", error=task["invalid"])
                    )
                total += 1
            if not total:
                raise ValueError("No screen candidates supplied")
            info = dict(
                schema=SCHEMA,
                job=uuid4().hex,
                created=time.time(),
                total=total,
                requests_sha256=hashes.hexdigest(),
                guards=guards,
                **config,
            )
            db.execute("INSERT INTO job VALUES (?,?,'ready',0,NULL)", (encode(info), digest(info)))
        return info

    def info(self):
        with self.transaction() as db:
            row = db.execute("SELECT info,hash FROM job").fetchone()
            info = json.loads(row["info"])
            if info["schema"] != SCHEMA or digest(info) != row["hash"]:
                raise ValueError("Changed job identity")
            return info

    def validate(self, info):
        """Never trust a cursor alone. Recheck sealed requests and all prior receipts."""
        if self.info() != info:
            raise ValueError("Changed job identity")
        hashes = hashlib.sha256()
        with self.transaction() as db:
            attempts = {}
            failures = {}
            for a in db.execute("SELECT * FROM attempts"):
                idx = a["idx"]
                if not 0 <= idx < info["total"] or a["state"] not in (
                    "committed",
                    "running",
                    "failed",
                    "interrupted",
                ):
                    raise ValueError("Unexpected attempt")
                if a["state"] == "failed":
                    failures[idx] = failures.get(idx, 0) + 1
                if a["state"] in ("committed", "running"):
                    if idx in attempts:
                        raise ValueError("Duplicate live or committed attempt")
                    attempts[idx] = a
            rows = db.execute("""SELECT t.*,r.result,r.hash FROM tasks t
                               LEFT JOIN receipts r USING(idx) ORDER BY idx""")
            total = 0
            for row in rows:
                if row["idx"] != total or row["digest"] != digest(json.loads(row["task"])):
                    raise ValueError("Changed screen request")
                hashes.update(row_digest(total, row["name"], row["digest"]).encode())
                a = attempts.get(total)
                if row["failures"] != failures.get(total, 0):
                    raise ValueError("Incorrect failure count")
                total += 1
                if row["result"] is not None:
                    item = read_result(row)
                    if item["id"] != row["name"] or row["state"] != item["status"]:
                        raise ValueError("Receipt identity mismatch")
                    if item["status"] == "error":
                        a = db.execute(
                            "SELECT * FROM attempts WHERE token=? AND idx=? AND state='failed'",
                            (item["attempt"], row["idx"]),
                        ).fetchone()
                        if (
                            row["idx"] in attempts
                            or a is None
                            or item["failures"] != row["failures"]
                        ):
                            raise ValueError("Unproven terminal worker error")
                    elif a is None:
                        if (
                            item["status"] == "pruned"
                            and info.get("prune")
                            and "attempt" not in item
                            and not db.execute(
                                "SELECT 1 FROM attempts WHERE idx=?", (row["idx"],)
                            ).fetchone()
                        ):
                            continue
                        if (
                            item["status"] != "invalid"
                            or "attempt" in item
                            or "invalid" not in json.loads(row["task"])
                        ):
                            raise ValueError("Missing committed attempt")
                        continue
                    elif a["state"] != "committed":
                        raise ValueError("Receipt for an unfinished attempt")
                    if (item["attempt"], item["slot"], item["request_sha256"]) != (
                        a["token"],
                        a["slot"],
                        row["digest"],
                    ):
                        raise ValueError("Attempt does not match receipt")
                elif row["state"] != ("running" if a is not None else "pending") or (
                    a is not None and a["state"] != "running"
                ):
                    raise ValueError("Missing screen result or claim")
            if (
                db.execute("SELECT count(*) FROM receipts").fetchone()[0]
                != db.execute(
                    "SELECT count(*) FROM tasks WHERE state NOT IN ('running','pending')"
                ).fetchone()[0]
                or total != info["total"]
                or hashes.hexdigest() != info["requests_sha256"]
            ):
                raise ValueError("Screen queue changed or incomplete")
            if info.get("prune"):
                return PrefixIndex.rebuild(self._ordered_results(db))
            return None

    @staticmethod
    def _ordered_results(db):
        for row in db.execute("""SELECT t.*,r.result,r.hash FROM receipts r
                             JOIN tasks t USING(idx) ORDER BY r.serial"""):
            result = read_result(row)
            yield (
                dict(
                    index=row["idx"],
                    id=row["name"],
                    task=json.loads(row["task"]),
                    token=result.get("attempt"),
                ),
                result,
            )

    def phase(self, phase, note=None):
        with self.transaction(write=True) as db:
            db.execute(
                "UPDATE job SET phase=?,note=?,stop=?", (phase, note, int(phase == "paused"))
            )
            if phase == "running" and self._has_confirmation(db):
                db.execute("DELETE FROM confirmation_progress")

    @staticmethod
    def _has_confirmation(db):
        return (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='confirmation_progress'"
            ).fetchone()
            is not None
        )

    @contextmanager
    def confirming(self, *, handoff=False):
        """Finish screening and expose the replay stop control in one transaction."""
        with self.transaction(write=True) as db:
            phase, stopped = db.execute("SELECT phase,stop FROM job").fetchone()
            if handoff:
                db.execute("UPDATE job SET phase='complete',note=NULL,stop=0")
            elif phase != "complete":
                raise ValueError("Resume the screening job to completion first")
            skip = handoff and stopped
            if not skip:
                # Older jobs have no such table. Read-only audits never create one.
                db.execute("""CREATE TABLE IF NOT EXISTS confirmation_progress (
                    stop INTEGER, dispatched INTEGER, current_id TEXT)""")
                db.execute("DELETE FROM confirmation_progress")
                db.execute("INSERT INTO confirmation_progress VALUES (0, 0, NULL)")
        if skip:
            yield None
            return
        try:
            yield self._dispatch_confirmation
        finally:
            with self.transaction(write=True) as db:
                db.execute("DELETE FROM confirmation_progress")

    def _dispatch_confirmation(self, case_id):
        # A stop and the next claim are ordered by the same write transaction.
        with self.transaction(write=True) as db:
            return (
                db.execute(
                    "UPDATE confirmation_progress SET dispatched=dispatched+1, current_id=? WHERE stop=0",
                    (case_id,),
                ).rowcount
                == 1
            )

    def stop(self):
        with self.transaction(write=True) as db:
            db.execute("UPDATE job SET stop=1 WHERE phase!='complete'")
            if self._has_confirmation(db):
                db.execute("UPDATE confirmation_progress SET stop=1")

    def status(self, *, progress=False):
        with self.transaction() as db:
            job = db.execute("SELECT phase,stop,note FROM job").fetchone()
            counts = dict(db.execute("SELECT state,count(*) FROM tasks GROUP BY state").fetchall())
            attempts = dict(
                db.execute("SELECT state,count(*) FROM attempts GROUP BY state").fetchall()
            )
            replay = None
            if progress and job["phase"] == "complete" and self._has_confirmation(db):
                replay = db.execute("SELECT * FROM confirmation_progress").fetchone()
        phase = job["phase"]
        interrupted = False
        if phase == "running" or replay is not None:
            try:
                # This reports a crashed owner without ever breaking a live lock.
                with FileLock(within(self.path, "owner.lock"), timeout=0):
                    interrupted = True
            except Timeout:
                pass
        active = {}
        if replay is not None:
            active["confirmation"] = dict(
                phase="interrupted" if interrupted else "running",
                stop_requested=bool(replay["stop"]),
                dispatched=replay["dispatched"],
                current_id=replay["current_id"],
            )
        elif interrupted:
            phase = "interrupted"
        return dict(
            schema=SCHEMA,
            **active,
            phase=phase,
            stop_requested=bool(job["stop"]),
            note=job["note"],
            total=sum(counts.values()),
            finished=sum(counts.values()) - counts.get("pending", 0) - counts.get("running", 0),
            counts=counts,
            attempts=attempts,
            certification_eligible=False,
        )

    @staticmethod
    def ticket(row, slot, worker, token):
        task = json.loads(row["task"])
        if digest(task) != row["digest"]:
            raise ValueError("Changed screen request")
        return dict(
            index=row["idx"],
            id=row["name"],
            slot=slot,
            worker=worker,
            token=token,
            task=task,
            digest=row["digest"],
        )

    @staticmethod
    def _nearby(rows, previous):
        """Prefer a warm selection. The oldest pending index anchors the window."""
        first = rows[0]
        if first["failures"]:
            return first
        warm = None
        for row in rows:
            if row["idx"] >= first["idx"] + 8 or row["failures"]:
                break
            plan = json.loads(row["task"])["plan"]
            if plan["stage"] != previous["stage"]:
                continue
            if all(plan.get(k) == previous.get(k) for k in ("operators", "runes", "crisis")):
                return row
            if warm is None:
                warm = row
        return first if warm is None else warm

    def claim(self, slot, worker, prefixes=None, *, previous=None):
        # Keep long runs of skipped variants from blocking status/stop and other slots.
        while True:
            with self.transaction(write=True) as db:
                if db.execute("SELECT stop FROM job").fetchone()[0]:
                    return None
                rows = db.execute(
                    "SELECT * FROM tasks WHERE state='pending' ORDER BY idx LIMIT ?",
                    (64 if prefixes is not None else (8 if previous else 1),),
                ).fetchall()
                if not rows:
                    return None
                if previous and prefixes is None and len(rows) > 1:
                    rows = [self._nearby(rows, previous)]
                for row in rows:
                    token = uuid4().hex
                    ticket = self.ticket(row, slot, worker, token)
                    if (
                        prefixes is not None
                        and (proof := prefixes.match(ticket["task"]))
                        and not db.execute(
                            "SELECT 1 FROM attempts WHERE idx=?", (row["idx"],)
                        ).fetchone()
                    ):
                        self._receipt(
                            db,
                            dict(index=row["idx"], id=row["name"]),
                            dict(status="pruned", source=proof),
                        )
                        continue
                    db.execute("UPDATE tasks SET state='running' WHERE idx=?", (row["idx"],))
                    db.execute(
                        "INSERT INTO attempts VALUES (?,?,?,?,?,NULL,'running',NULL)",
                        (token, row["idx"], slot, worker, time.time()),
                    )
                    return ticket

    def outstanding(self):
        with self.transaction() as db:
            return [
                self.ticket(row, row["slot"], row["worker"], row["token"])
                for row in db.execute("""SELECT t.*,a.slot,a.worker,a.token FROM tasks t
                  JOIN attempts a USING(idx) WHERE a.state='running'""")
            ]

    @staticmethod
    def _receipt(db, ticket, result):
        idx = ticket["index"]
        entry = dict(result, index=idx, id=ticket["id"], certification_eligible=False)
        if "token" in ticket:
            entry.update(
                attempt=ticket["token"], slot=ticket["slot"], request_sha256=ticket["digest"]
            )
        db.execute(
            "INSERT INTO receipts(idx,result,hash) VALUES(?,?,?)",
            (idx, encode(entry), digest(entry)),
        )
        db.execute("UPDATE tasks SET state=? WHERE idx=?", (entry["status"], idx))

    @staticmethod
    def _finish(db, ticket, state, error=None):
        if (
            db.execute(
                """UPDATE attempts SET state=?,finished=?,error=?
                         WHERE idx=? AND token=? AND state='running'""",
                (state, time.time(), error, ticket["index"], ticket["token"]),
            ).rowcount
            != 1
        ):
            raise ValueError("Stale screen attempt")

    def commit(self, ticket, result):
        with self.transaction(write=True) as db:
            self._finish(db, ticket, "committed")
            self._receipt(db, ticket, result)

    def fail(self, ticket, error, retries, *, interrupted=False):
        with self.transaction(write=True) as db:
            self._finish(db, ticket, "interrupted" if interrupted else "failed", error)
            idx = ticket["index"]
            db.execute(
                "UPDATE tasks SET state='pending', failures=failures+? WHERE idx=?",
                (int(not interrupted), idx),
            )
            failed = db.execute("SELECT failures FROM tasks WHERE idx=?", (idx,)).fetchone()[0]
            if not interrupted and failed > retries:
                self._receipt(db, ticket, dict(status="error", error=error, failures=failed))

    def committed(self):
        # Never keep a read transaction open while the caller scans a large recording.
        after = 0
        through = self.watermark()
        while True:
            with self.transaction() as db:
                rows = db.execute(
                    """SELECT t.*,a.slot,a.worker,a.token,a.started,a.finished,r.serial,r.result,r.hash
                    FROM receipts r JOIN tasks t USING(idx) JOIN attempts a USING(idx)
                    WHERE a.state='committed' AND r.serial>? AND r.serial<=?
                    ORDER BY r.serial LIMIT 64""",
                    (after, through),
                ).fetchall()
            if not rows:
                break
            for row in rows:
                after = row["serial"]
                ticket = self.ticket(row, row["slot"], row["worker"], row["token"])
                ticket.update(started=row["started"], finished=row["finished"])
                yield ticket, read_result(row)

    def watermark(self):
        with self.transaction() as db:
            return db.execute("SELECT coalesce(max(serial),0) FROM receipts").fetchone()[0]

    def results(self, after=0):
        while True:
            with self.transaction() as db:
                rows = db.execute(
                    "SELECT * FROM receipts WHERE serial>? ORDER BY serial LIMIT 64", (after,)
                ).fetchall()
            if not rows:
                return
            for row in rows:
                after = row["serial"]
                yield after, read_result(row)

    def lookup(self, name):
        with self.transaction() as db:
            row = db.execute(
                "SELECT r.* FROM receipts r JOIN tasks t USING(idx) WHERE t.name=?", (name,)
            ).fetchone()
            if row is None:
                raise ValueError(f"No completed case named {name}")
            return read_result(row)

    def plan(self, name):
        with self.transaction() as db:
            row = db.execute("SELECT task,digest FROM tasks WHERE name=?", (name,)).fetchone()
            if row is None:
                raise KeyError(name)
            task = json.loads(row["task"])
            if digest(task) != row["digest"]:
                raise ValueError("Changed screen request")
            return task
