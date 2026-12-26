"""Resident, dynamically scheduled Player slots. Strict evaluation remains separate."""

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import wraps
from pathlib import Path

from filelock import FileLock, Timeout

from akmw.contracts.errors import AKMWError
from akmw.infra.paths import within

from .ledger import Ledger, directory
from .prefix import PrefixIndex
from .receipt import discard_verified_scratch, folder, verify, verify_summary
from .spec import Requests, at_frame, first_leak, hp_below, unit_left
from .worker import Worker, runtime, verify_identity

__all__ = ["ScreenJob", "SimPool", "at_frame", "first_leak", "hp_below", "unit_left"]


class ScreenJob:
    """One immutable queue. Results stream in commit order, with stable input indexes."""

    def __init__(self, ledger, info, policy=None):
        if type(info.get("client_clock", False)) is not bool or (
            info.get("client_clock")
            and (
                info.get("fast_opening") is not True
                or type(info.get("batch")) is not int
                or info["batch"] != 1
            )
        ):
            raise ValueError("Invalid client clock job settings")
        if type(info.get("aligned_clock", False)) is not bool or (
            info.get("aligned_clock") and info.get("client_clock")
        ):
            raise ValueError("Invalid aligned clock job settings")
        self.ledger = ledger
        self.path = ledger.path
        self.info = info
        self.policy = policy
        self.prefixes = PrefixIndex() if info.get("prune") else None
        self._cursor = 0
        self._thread = None
        self._error = None
        self.confirmation = None
        self._wake = threading.Event()
        self._finished = threading.Event()

    @classmethod
    def open(cls, root, out):
        ledger = Ledger(directory(Path(root).resolve(), out))
        if not ledger.db.is_file():
            raise ValueError("No screening job at that path")
        return cls(ledger, ledger.info())

    def status(self):
        return self.ledger.status(progress=True)

    def stop(self):
        """Stop claiming work. Let in-flight cases reach a verifiable boundary."""
        self.ledger.stop()

    def request(self, case_id):
        return self.ledger.plan(str(case_id))

    def result(self, case_id):
        return self.ledger.lookup(str(case_id))

    def rewind_window(self, case_id, at):
        return self.rewind_windows(case_id, [at])[0]

    def rewind_windows(self, case_id, frames):
        """Inspect one case in one pass, preserving the requested order."""
        from ..rewind import _windows
        from ..runtime import sha256

        entry = self.result(case_id)
        if self.info["record"] != "full" or "directory" not in entry:
            raise ValueError("Choose a played case recorded in full")
        path = within(folder(self.path, {"token": entry["attempt"]}), "frames.jsonl")
        if entry["id"] != str(case_id) or sha256(path) != entry["sha256"]["frames.jsonl"]:
            raise AKMWError("TRACE_GAP", "Screen frame archive changed")
        return _windows(path, entry, frames)

    def replay_plan(self, case_id):
        """Return a fresh strict plan, requiring independent evaluation."""
        entry = self.result(case_id)
        if entry["status"] not in ("won", "lost") or entry["submitted"] != entry["witnessed"]:
            raise ValueError("Use a natural terminal with witnessed commands")
        actions = [row["action"] for row in entry["actions"]]
        if any("instance_uid" in a for a in actions):
            raise ValueError("Session-local unit identifiers cannot be replayed")
        return dict(self.request(case_id)["plan"], actions=actions)

    def results(self, *, history=False):
        """A resumed job normally yields only newly committed cases."""
        cursor = 0 if history else self._cursor
        while True:
            self._wake.clear()
            active = self._thread is not None and self._thread.is_alive()
            for cursor, result in self.ledger.results(cursor):
                yield result
            if not active:
                break
            self._wake.wait(0.25)
        if self._error:
            raise self._error

    def wait(self):
        if self._thread:
            self._finished.wait()
            self._thread.join()
        if self._error:
            raise self._error
        status = self.status()
        if self.confirmation is not None:
            status["confirmation"] = self.confirmation
        return status

    def stats(self):
        """Timing snapshot for committed battles only. No Player required."""
        from .timing import report

        return report(self.ledger.committed())

    def _verified_cases(self, selected=None):
        """Check the ledger once and reopen only requested battle files."""
        self.ledger.validate(self.info)
        executions = {}
        sessions = set()
        for ticket, entry in self.ledger.committed():
            if "session" in entry:
                key = (ticket["worker"], entry["session"])
                if key in sessions:
                    raise ValueError("Duplicate screen worker session")
                sessions.add(key)
            if selected is not None and ticket["id"] not in selected:
                continue
            if self.info["record"] == "full":
                actual, _ = verify(None, self.path, self.info, ticket, archived=True)
                if any(entry.get(k) != v for k, v in actual.items()):
                    raise ValueError(f"Screen proof mismatch at index {ticket['index']}")
            else:
                verify_summary(self.path, self.info, ticket, entry, executions)
                actual = None
            yield ticket, actual

    def verify_fork(self, trial, case_ids):
        """Compare a saved trial with independent full battles in plan order, offline."""
        from ..rewind import verify_fork

        return verify_fork(Path(trial), case_ids, screen_job=self)

    def verify(self):
        """Offline ledger audit. Full mode additionally rereads every raw battle."""
        checked = receipts = 0
        for _, actual in self._verified_cases():
            checked += int(actual is not None and "frame" in actual)
            receipts += 1
        return dict(
            self.ledger.status(),
            verified_battles=checked,
            verified_worker_receipts=receipts,
            record=self.info["record"],
        )

    def _commit(self, pool, ticket, identity=None):
        archive = folder(self.path, ticket)
        retained = (
            identity is None
            and self.info["record"] == "full"
            and all((archive / f).is_file() for f in ("record.json", "frames.jsonl"))
        )
        try:
            result, scratch = verify(
                pool.install, self.path, self.info, ticket, identity, archived=retained
            )
        except (AKMWError, FileNotFoundError, ValueError, TypeError, KeyError, IndexError) as error:
            # Only an outstanding receipt can be retried here. Live failures go
            # through _run_slot so it can retire the worker before retrying.
            if identity is not None or (isinstance(error, AKMWError) and error.code != "TRACE_GAP"):
                raise
            code = error.code if isinstance(error, AKMWError) else type(error).__name__
            self.ledger.fail(
                ticket, f"Invalid recovered receipt: {code}: {error}", self.info["retries"]
            )
            return
        self.ledger.commit(ticket, result)
        if self.prefixes is not None:
            self.prefixes.add(ticket, result)
        self._wake.set()
        # Recovered jobs can refer to an older, external installation. Only
        # discard scratch files from the live worker that acknowledged them.
        if identity is not None:
            discard_verified_scratch(scratch)

    def _recover(self, pool):
        for ticket in self.ledger.outstanding():
            if (folder(self.path, ticket) / "done.json").is_file():
                self._commit(pool, ticket)
            else:
                self.ledger.fail(
                    ticket,
                    "Interrupted before worker receipt",
                    self.info["retries"],
                    interrupted=True,
                )

    def _attempt(self, pool, worker, ticket):
        try:
            identity = worker.run(ticket)
        except (OSError, RuntimeError, ValueError, KeyError, IndexError, TypeError):
            # The response can be lost after the worker published a durable receipt.
            # Quiesce the producer before inspecting the attempt directory.
            worker.close(force=True)
            if worker.identity is None or not (folder(self.path, ticket) / "done.json").is_file():
                raise
            self._commit(pool, ticket, worker.identity)
            return False
        self._commit(pool, ticket, identity)
        return worker.count < pool.recycle

    def _run_slot(self, pool, slot):
        worker = pool._take_worker(self, slot)
        failed_starts = 0
        previous = None
        try:
            while ticket := self.ledger.claim(slot, worker.key, self.prefixes, previous=previous):
                previous = None
                folder(self.path, ticket).mkdir()
                try:
                    reuse = self._attempt(pool, worker, ticket)
                except AKMWError as error:
                    if error.code in ("VERSION_MISMATCH", "CAPABILITY_UNAVAILABLE", "PATH_UNSAFE"):
                        self.ledger.stop()
                        self.ledger.fail(ticket, str(error), self.info["retries"], interrupted=True)
                        raise
                    # Bad evidence is never a gameplay outcome. Keep the trial for diagnosis.
                    fault = f"{error.code}: {error}"
                except (
                    OSError,
                    RuntimeError,
                    ValueError,
                    KeyError,
                    IndexError,
                    TypeError,
                ) as error:
                    fault = f"{type(error).__name__}: {error}"
                else:
                    failed_starts = 0
                    if not reuse:
                        worker.close()
                        worker = Worker(pool, self, slot)
                    elif pool.workers > 1 and self.prefixes is None:
                        previous = ticket["task"]["plan"]
                    continue
                worker.close(force=True)
                # A bad candidate must not exhaust the retry budget of other cases.
                # A slot that repeatedly fails before the handshake cannot serve any.
                failed_starts = failed_starts + 1 if worker.identity is None else 0
                if failed_starts >= 2:
                    self.ledger.stop()
                    self.ledger.fail(ticket, fault, self.info["retries"], interrupted=True)
                    raise AKMWError("BACKEND_LOST", f"Repeated slot {slot} failures. {fault}")
                self.ledger.fail(ticket, fault, self.info["retries"])
                worker = Worker(pool, self, slot)
        except BaseException:
            self.ledger.stop()
            worker.close(force=True)
            raise
        finally:
            pool._return_worker(worker, slot)

    def _run(self, pool, count, locks, slots, confirmation=None):
        try:
            with ThreadPoolExecutor(max_workers=count, thread_name_prefix="ark-screen") as workers:
                futures = [workers.submit(self._run_slot, pool, i) for i in range(1, count + 1)]
                for future in futures:
                    future.result()
            status = self.status()
            complete = status["finished"] == status["total"]
            if not complete or confirmation is None:
                self.ledger.phase("complete" if complete else "paused")
                return
        except BaseException as error:
            self._error = error
            self.ledger.phase("paused", str(error)[:1200])
        else:
            # Keep the queue lock, release only the slots. A failed handoff
            # leaves a completed screening job that can be confirmed later.
            try:
                with self.ledger.confirming(handoff=True) as dispatch:
                    if dispatch is None:
                        return
                    from akmw.application.confirmation import confirm_handoff

                    slots.close()
                    if status["counts"].get("won") and pool._resident is not None:
                        pool._drain()
                    self.confirmation = confirm_handoff(
                        pool.root, self.path, dispatch=dispatch, **confirmation
                    )
            except BaseException as error:
                self._error = error
        finally:
            try:
                locks.close()
            finally:
                self._finished.set()
                self._wake.set()


def _exclusive(operation):
    """Only one caller may reserve or reassign slots at a time."""

    @wraps(operation)
    def run(self, *args, **kwargs):
        if not self._submission.acquire(blocking=False):
            raise ValueError("This pool is busy")
        try:
            return operation(self, *args, **kwargs)
        finally:
            self._submission.release()

    return run


class SimPool:
    """One active job per pool. Workers retain engine resources, never a prior battle."""

    keep_alive = False
    _resident = None
    _automatic_batch = False

    def __init__(
        self,
        root,
        *,
        config=None,
        workers=1,
        batch=None,
        timeout=300,
        recycle=250,
        policy_timeout=30,
        keep_alive=False,
    ):
        from .. import ArkRogueEvaluator

        self._automatic_batch = batch is None
        if self._automatic_batch:
            batch = 256
        if (
            any(
                type(n) is not int or n < 1
                for n in (workers, batch, timeout, recycle, policy_timeout)
            )
            or batch > 256
        ):
            raise ValueError("Use positive integer limits and a step batch <= 256")
        if type(keep_alive) is not bool:
            raise ValueError("keep_alive must be a boolean")
        self.keep_alive = keep_alive
        self._submission = threading.Lock()
        self.root = Path(root).resolve()
        if config is None and (self.root / ".akmw.local/arkrogue-screen.json").is_file():
            config = ".akmw.local/arkrogue-screen.json"
        self.install = ArkRogueEvaluator.from_project(self.root, config).installation
        self.workers = workers
        self.batch = batch
        self.timeout = timeout
        self.policy_timeout = policy_timeout
        self.callbacks = threading.BoundedSemaphore(workers)
        self.recycle = recycle
        self._current = None

    def __enter__(self):
        if self.keep_alive:
            if self._resident is not None:
                raise ValueError("This pool is already open")
            self._resident = {}
            self._leases = ExitStack()
            self._leased = 0
        return self

    def __exit__(self, exc_type, *_):
        try:
            if self._current:
                if self._current._thread.is_alive():
                    self._current.stop()
                if exc_type is None:
                    self._current.wait()
                else:
                    self._current._thread.join()
        finally:
            if self._resident is not None:
                try:
                    self._drain()
                finally:
                    self._resident = None
                    self._current = None

    def _drain(self):
        """Release parked Players before reusing their slots for ordinary runs."""
        idle = list(self._resident.values())
        self._resident.clear()
        try:
            if idle:
                with ThreadPoolExecutor(max_workers=len(idle)) as threads:
                    finished = [threads.submit(w.close) for w in idle]
                    for result in finished:
                        result.result()
        finally:
            self._leased = 0
            self._leases.close()

    @staticmethod
    def _confirmation(confirm, limit, config):
        if type(confirm) is not bool or (
            limit is not None and (type(limit) is not int or limit < 1)
        ):
            raise ValueError("Use confirm=True and a positive confirm_limit")
        if not confirm and (limit is not None or config is not None):
            raise ValueError("Confirmation options require confirm=True")
        return dict(limit=limit, config=config) if confirm else None

    def _take_worker(self, job, slot):
        if self._resident is not None:
            worker = self._resident.pop(slot, None)
            if worker is not None:
                if worker.process.poll() is not None:
                    worker.close(force=True)
                else:
                    try:
                        verify_identity(worker.identity, job.info)
                    except AKMWError:
                        # Opening and clock modes are fixed for the life of the process.
                        worker.close()
                    else:
                        try:
                            worker.attach(job)
                        except BaseException:
                            worker.close(force=True)
                            raise
                        return worker
        return Worker(self, job, slot)

    def _return_worker(self, worker, slot):
        if self._resident is not None and worker.process is not None and worker.identity:
            try:
                worker.park()
                self._resident[slot] = worker
            except BaseException:
                worker.close(force=True)
                raise
        else:
            worker.close()

    def _slot_lock(self, slot):
        # Allow a short Windows file-handle handoff after a previous process exits.
        return FileLock(
            within(self.install.state(slot), ".screen.lock"), timeout=0.15, thread_local=False
        )

    def _lock_slots(self, count, locks):
        # Retain the slot lock for exactly as long as its process can be reused.
        # Job ledgers still have individual lifetimes, including during resume.
        start = self._leased if self._resident is not None else 0
        with ExitStack() as added:
            for i in range(start + 1, count + 1):
                added.enter_context(self._slot_lock(i))
            if self._resident is None:
                locks.enter_context(added.pop_all())
            elif count > start:
                self._leases.enter_context(added.pop_all())
                self._leased = count

    def _check(self, policy, policy_id):
        if self.keep_alive and self._resident is None:
            raise ValueError("Use a with block for keep_alive=True")
        if self._current and self._current._thread.is_alive():
            raise ValueError("This pool is busy")
        if (
            policy is None
            and policy_id is not None
            or policy is not None
            and (not callable(policy) or not isinstance(policy_id, str) or not policy_id.strip())
        ):
            raise ValueError("Pass both a callable and a stable policy_id")
        identity = runtime(self.install, self.workers)
        if (
            self.keep_alive
            and not (self.install.repo / "src/arkrogue/experiments/screen_pool.py").is_file()
        ):
            raise AKMWError(
                "CAPABILITY_UNAVAILABLE",
                "Cross-job reuse needs the pooled ArkRogue driver. Use keep_alive=False or update it.",
            )
        return identity

    def _batch_for(self, fast_opening, *, client_clock=False, archived=None):
        """Resolve once per job. Explicit limits must also match on resume."""
        limit = 1 if client_clock else (256 if fast_opening else 64)
        if self._automatic_batch and self.batch == 256:
            if type(archived) is int and 1 <= archived <= limit:
                return archived
            return limit
        return self.batch

    @_exclusive
    def fork(self, plans, *, out, at, through, slot=1, references=None):
        """Compare suffixes of one live snapshot in a dedicated, disposable session.

        The returned experiment is never a queue result or independent evidence.
        If this slot was warm, its regular process is retired before the trial.
        """
        from .. import ArkRogueEvaluator
        from ..rewind import fork

        batch = self._batch_for(False)
        if type(slot) is not int or not 1 <= slot <= self.workers or batch > 64:
            raise ValueError("Use a pool slot and at most 64 frames per step for live rewind")
        self._check(None, None)
        with ExitStack() as locks:
            if self._resident is not None and slot <= self._leased:
                worker = self._resident.pop(slot, None)
                if worker is not None:
                    worker.close(force=worker.process.poll() is not None)
            else:
                try:
                    locks.enter_context(self._slot_lock(slot))
                except Timeout as error:
                    raise AKMWError("LEASE_BUSY", "Player slot is in use") from error
            return fork(
                ArkRogueEvaluator(self.root, self.install),
                list(plans),
                at=at,
                through=through,
                slot=slot,
                batch=batch,
                out=out,
                references=[self.root / p for p in references] if references is not None else None,
            )

    @_exclusive
    def submit(
        self,
        plans,
        *,
        out,
        horizon=11000,
        stop_when=(),
        observe=(),
        record="summary",
        policy=None,
        policy_id=None,
        decide_at=(),
        retries=1,
        fast_opening=True,
        client_clock=False,
        prune=False,
        confirm=False,
        confirm_limit=None,
        confirm_config=None,
    ):
        confirmation = self._confirmation(confirm, confirm_limit, confirm_config)
        if type(prune) is not bool or (prune and policy is not None):
            raise ValueError("Prefix pruning is only for static plans")
        batch = self._batch_for(fast_opening, client_clock=client_clock)
        if type(client_clock) is not bool or (
            client_clock and (not fast_opening or batch != 1 or confirm)
        ):
            raise ValueError("Client clock requires fast_opening=True, batch=1 and confirm=False")
        if type(fast_opening) is not bool or (not fast_opening and batch > 64):
            raise ValueError("Frame batches above 64 require the fast screening mode")
        if record not in ("full", "summary") or type(retries) is not int or not 0 <= retries <= 10:
            raise ValueError("record must be full or summary, retries in 0..10")
        identity = self._check(policy, policy_id)
        ledger = Ledger(directory(self.root, out))
        validator = Requests(
            self.install,
            self.workers,
            dict(
                horizon=horizon,
                observe=list(observe),
                stop_when=list(stop_when),
                decide_at=list(decide_at),
            ),
            policy,
            client_clock=client_clock,
        )
        info = ledger.create(
            plans,
            validator,
            dict(
                runtime=identity,
                batch=batch,
                fast_opening=fast_opening,
                client_clock=client_clock,
                aligned_clock=not client_clock,
                prune=prune,
                policy_id=policy_id,
                retries=retries,
                record=record,
            ),
        )
        return self._start(ScreenJob(ledger, info, policy), resume=False, confirmation=confirmation)

    @_exclusive
    def resume(
        self,
        out,
        *,
        policy=None,
        policy_id=None,
        confirm=False,
        confirm_limit=None,
        confirm_config=None,
    ):
        confirmation = self._confirmation(confirm, confirm_limit, confirm_config)
        job = ScreenJob.open(self.root, out)
        client_clock = job.info.get("client_clock", False)
        if client_clock and confirm:
            raise ValueError("Client clock cannot use automatic confirmation")
        identity = self._check(policy, policy_id)
        if (
            job.info["runtime"] != identity
            or job.info.get("aligned_clock", False) is not (not client_clock)
            or type(job.info["batch"]) is not int
            or job.info["batch"]
            != self._batch_for(
                job.info.get("fast_opening", False),
                client_clock=client_clock,
                archived=job.info["batch"],
            )
            or job.info["policy_id"] != policy_id
        ):
            raise AKMWError(
                "VERSION_MISMATCH", "Use the original Player, data, driver, batch and policy"
            )
        job.policy = policy
        return self._start(job, resume=True, confirmation=confirmation)

    def _start(self, job, resume, confirmation=None):
        locks = ExitStack()
        try:
            locks.enter_context(job.ledger.lock)
            slots = locks.enter_context(ExitStack())
            if resume:
                job.prefixes = job.ledger.validate(job.info)
                job._cursor = job.ledger.watermark()
            status = job.status()
            count = min(self.workers, max(1, status["total"] - status["finished"]))
            if status["total"] > status["finished"]:
                self._lock_slots(count, slots)
            job.ledger.phase("running")
            try:
                job._recover(self)
            except BaseException as exc:
                job.ledger.phase("paused", str(exc)[:1200])
                raise
            job._thread = threading.Thread(
                target=job._run, args=(self, count, locks, slots, confirmation), name="ark-queue"
            )
            job._thread.start()
            self._current = job
            return job
        except BaseException as error:
            locks.close()
            if isinstance(error, Timeout):
                raise AKMWError(
                    "LEASE_BUSY", "Screen job or Player slot is already in use"
                ) from error
            raise
