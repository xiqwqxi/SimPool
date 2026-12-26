"""Own just our worker interpreter. Its Player already has a kill-on-close job."""

import json
import os
import queue
import subprocess
import threading
import time
from uuid import uuid4

from akmw.contracts.errors import AKMWError
from akmw.infra.paths import within

from ..runtime import sha256, write
from .spec import decide, digest, encode

PROTOCOL = "akmw-screen/1"
PREFIX = PROTOCOL.encode() + b" "


def runtime(installation, workers):
    installation.check(workers)
    driver = installation.repo / "src/arkrogue/experiments"
    if not (driver / "screen.py").is_file() or not (driver / "screen_case.py").is_file():
        raise AKMWError("CONFIG_MISSING", "Install the ArkRogue screening worker")
    material = None
    for number in range(1, workers + 1):
        versions = json.loads((installation.state(number) / "game-versions.json").read_bytes())
        v = versions["installed"][versions["active"]]
        keys = (
            "material_version",
            "catalog_sha256",
            "manifest_sha256",
            "binary_sha256",
            "metadata_sha256",
        )
        current = {k: v[k] for k in keys}
        if material is not None and current != material:
            raise AKMWError("VERSION_MISMATCH", "Different slot materials")
        material = current
    return dict(
        action_timing="held",
        player_sha256=installation.player_sha256,
        material=material["material_version"],
        materials=material,
        table_sha256=sha256(installation.table),
        stage_table_sha256=sha256(installation.table.with_name("stage_table.json")),
        driver_sha256=digest(
            {
                p.relative_to(driver.parent).as_posix(): sha256(p)
                for p in driver.parent.rglob("*.py")
            }
        ),
    )


def verify_identity(identity, info):
    keys = ("player_sha256", "material", "table_sha256", "stage_table_sha256")
    if (
        not isinstance(identity, dict)
        or type(identity.get("pid")) is not int
        or identity["pid"] <= 0
        or identity.get("muted") is not True
        or type(identity.get("batch")) is not int
        or identity.get("batch") != info["batch"]
        or identity.get("action_timing") != info["runtime"].get("action_timing")
        or any(identity.get(k) != info["runtime"][k] for k in keys)
    ):
        raise AKMWError("VERSION_MISMATCH", "Different or unverified screening Player")
    if (
        "driver_sha256" in info["runtime"]
        and identity.get("driver_sha256") != info["runtime"]["driver_sha256"]
    ):
        raise AKMWError("VERSION_MISMATCH", "Unverified screening driver")
    if "fast_opening" in info and identity.get("fast_opening") is not info["fast_opening"]:
        raise AKMWError("CAPABILITY_UNAVAILABLE", "Unverified opening mode")
    if identity.get("client_clock", False) is not info.get("client_clock", False):
        raise AKMWError("CAPABILITY_UNAVAILABLE", "Unverified client clock mode")
    if identity.get("aligned_clock", False) is not info.get("aligned_clock", False):
        raise AKMWError("CAPABILITY_UNAVAILABLE", "Unverified aligned clock mode")
    if info["guards"] and identity.get("guards") is not True:
        raise AKMWError(
            "CAPABILITY_UNAVAILABLE", "Native event stops require the screen-step build"
        )


def run_policy(policy, limit, deadline, case_id, state):
    """A blocking callback cannot pin the slot, nor create unbounded callback threads."""
    if not limit.acquire(blocking=False):
        raise RuntimeError("Previous policy calls are still running")
    result = queue.Queue(maxsize=1)

    def call():
        try:
            answer = policy(case_id, state), None
        except BaseException as exc:
            answer = None, exc
        finally:
            limit.release()
        result.put(answer)

    try:
        threading.Thread(target=call, name="screen-policy", daemon=True).start()
    except BaseException:
        limit.release()
        raise
    try:
        answer, error = result.get(timeout=max(0, deadline - time.monotonic()))
    except queue.Empty as exc:
        raise TimeoutError("Policy exceeded its decision deadline") from exc
    if error is not None:
        if not isinstance(error, Exception):
            raise RuntimeError(f"Policy raised {type(error).__name__}") from error
        raise error
    return answer


def _writer(pipe, outbox, inbox):
    """A blocked pipe must never prevent the slot owner enforcing its deadline."""
    try:
        with pipe:
            while (line := outbox.get()) is not None:
                pipe.write(line)
                pipe.flush()
    except (OSError, ValueError):
        inbox.put(None)


def _pump(output, inbox, log):
    try:
        with output:
            for line in output:
                if line.startswith(PREFIX):
                    inbox.put(line[len(PREFIX) :])
                else:
                    log(line)
    finally:
        inbox.put(None)


class Worker:
    def __init__(self, pool, job, slot):
        self.pool = pool
        self.job = job
        self.slot = slot
        self.key = uuid4().hex
        self.directory = within(job.path, "workers/" + self.key)
        self.inbox = queue.Queue()
        self.outbox = queue.Queue()
        self.process = None
        self.identity = None
        self.count = 0
        self.before = 0
        self.bound = False
        self._log_lock = threading.Lock()

    def _log(self, line):
        # A resident process may outlive the job directory. Never append diagnostics
        # after a completed job has released its lease.
        with self._log_lock:
            if self.directory is not None and self.directory.is_dir():
                with (self.directory / "worker.log").open("ab") as log:
                    log.write(line)

    def attach(self, job):
        """Allocate an independent archive identity. Bind only if assigned work."""
        if self.job is not None or self.process is None:
            raise RuntimeError("Expected an idle worker")
        self.key = uuid4().hex
        self.job = job
        self.before = self.count
        self.started = time.time()
        with self._log_lock:
            self.directory = within(job.path, "workers/" + self.key)

    def park(self):
        with self._log_lock:
            if self.bound:
                write(
                    self.directory / "worker.json",
                    dict(
                        started=self.started,
                        finished=time.time(),
                        slot=self.slot,
                        cases=self.count - self.before,
                        process_cases=self.count,
                        closed=False,
                        returned_to_pool=True,
                    ),
                )
            self.directory = None
            self.job = None
            self.bound = False

    def _bind(self, deadline):
        with self._log_lock:
            self.directory.mkdir()
            (self.directory / "worker.log").touch(exist_ok=False)
        self.send(cmd="bind", pid=self.identity["pid"], directory=str(self.directory))
        answer = self.read(deadline)
        if (
            answer.get("event") != "bound"
            or answer.get("key") != self.key
            or answer.get("worker") != self.identity
            or json.loads((self.directory / "execution.json").read_bytes()) != self.identity
        ):
            raise RuntimeError("Missing pooled worker acknowledgement")
        verify_identity(self.identity, self.job.info)
        self.bound = True

    def start(self):
        env = dict(
            os.environ,
            ARKROGUE_STATE_ROOT=str(self.pool.install.state(self.slot)),
            ARKROGUE_QUIET="1",
            ARKROGUE_HEADLESS="1",
            ARKROGUE_EXPERIMENT="1",
            ARKROGUE_SCREEN_PARENT=str(os.getpid()),
            ARKROGUE_SCREEN_FAST="1" if self.job.info.get("fast_opening") else "0",
            PYTHONUTF8="1",
        )
        if self.job.info.get("client_clock"):
            env["ARKROGUE_CLIENT_CLOCK"] = "1"
        else:
            env.pop("ARKROGUE_CLIENT_CLOCK", None)
        self.directory.mkdir()
        (self.directory / "worker.log").touch(exist_ok=False)
        command = [
            str(self.pool.install.interpreter),
            "-B",
            "-u",
            "-m",
            "arkrogue.experiments.screen",
            "--client",
            str(self.pool.install.client),
            "--table",
            str(self.pool.install.table),
            "--out",
            str(self.directory),
            "--batch",
            str(self.job.info["batch"]),
        ]
        if self.pool.keep_alive:
            command.extend(["--pool-root", str(self.pool.root)])
        self.started = time.time()
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=self.pool.install.repo,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.reader = threading.Thread(
            target=_pump,
            args=(self.process.stdout, self.inbox, self._log),
            daemon=True,
        )
        self.reader.start()
        self.writer = threading.Thread(
            target=_writer, args=(self.process.stdin, self.outbox, self.inbox), daemon=True
        )
        self.writer.start()

    def send(self, **message):
        self.outbox.put(encode(message).encode() + b"\n")

    def read(self, deadline):
        try:
            line = self.inbox.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty as error:
            raise TimeoutError(f"Screen timeout in worker {self.key}") from error
        if not line:
            raise RuntimeError(f"Screen worker {self.key} exited before acknowledgement")
        message = json.loads(line)
        if not isinstance(message, dict):
            raise RuntimeError("Expected a JSON object from the screen worker")
        return message

    def run(self, ticket):
        if self.process is None:
            self.start()
        deadline = time.monotonic() + self.pool.timeout
        if self.identity is not None and not self.bound:
            self._bind(deadline)
        token = ticket["token"]
        task = ticket["task"]
        self.send(
            cmd="run",
            token=token,
            digest=ticket["digest"],
            task=task,
            selective_witness=self.job.info["record"] == "summary" and bool(task["decide_at"]),
        )
        if self.identity is None:
            hello = self.read(deadline)
            identity = hello.get("worker")
            if hello["event"] != "ready" or identity != json.loads(
                (self.directory / "execution.json").read_bytes()
            ):
                raise RuntimeError("Missing screen worker handshake")
            verify_identity(identity, self.job.info)
            self.identity = identity
            self.bound = True
            self.send(cmd="accept", pid=identity["pid"])
        last = -1
        while True:
            message = self.read(deadline)
            if message.get("token") != token:
                raise RuntimeError("Stale screen response")
            if message["event"] == "done":
                self.count += 1
                return self.identity
            if message["event"] != "decision":
                raise RuntimeError("Unexpected screen message")
            state = message["state"]
            t = state["frame"]
            if (
                not last < t <= (task["horizon"])
                or (
                    t not in task["decide_at"]
                    and not any(g.get("at") == t for g in task["stop_when"])
                )
                or state["pid"] != self.identity["pid"]
                or state["stage_id"] != task["plan"]["stage"]
                or state["observed_seed"] != task["plan"]["seed"]
                or not state["paused"]
                or state["pending_ops"]
                or not state["is_playing"]
            ):
                raise RuntimeError("Unexpected policy boundary")
            last = t

            def policy(case_id, snapshot):
                until = min(deadline, time.monotonic() + self.pool.policy_timeout)
                return run_policy(self.job.policy, self.pool.callbacks, until, case_id, snapshot)

            decision = decide(ticket, state, policy)
            self.send(cmd="decision", token=token, frame=t, decision=decision)

    def close(self, *, force=False):
        p = self.process
        if p is None:
            return
        normal = False
        try:
            if not force and p.poll() is None:
                self.send(cmd="close")
                normal = self.read(time.monotonic() + 30).get("event") == "closed"
                p.wait(timeout=10)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
            normal = False
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=15)
            self.outbox.put(None)
            if hasattr(self, "writer"):
                self.writer.join(timeout=5)
            else:
                p.stdin.close()
            if hasattr(self, "reader"):
                self.reader.join(timeout=5)
            else:
                p.stdout.close()
            self.process = None
            if self.directory is not None and self.directory.is_dir():
                write(
                    self.directory / "worker.json",
                    dict(
                        started=self.started,
                        finished=time.time(),
                        slot=self.slot,
                        cases=self.count - self.before,
                        closed=normal,
                        return_code=p.returncode,
                    ),
                )
        if not force and (not normal or p.returncode):
            raise AKMWError("BACKEND_LOST", f"Worker did not close cleanly: {self.key}")
