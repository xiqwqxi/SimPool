"""Coordinate one resident Player, resource acknowledgements and battle lifetimes."""

from __future__ import annotations

from dataclasses import dataclass
import copy
import hashlib
import inspect
import json
import os
from pathlib import Path
import threading
import time
import uuid

from arkrogue.core.layout import ResourceLayout, os_path
from arkrogue.core.errors import DomainError, TaskCancelled
from arkrogue.player.control import PlayerClient
from arkrogue.player.protocol import PlayerState
from arkrogue.core.runtime_paths import STATE
from arkrogue.core.files import atomic_json
from .process import PlayerProcess
from .bridge import ResourceBridge


@dataclass(frozen=True)
class ConnectedPreparation:
    record: Path
    record_sha256: str
    generation: str
    context: tuple
    complete: bool


@dataclass(frozen=True)
class StartupDeployment:
    record: Path
    record_sha256: str
    context: tuple
    inventory: dict
    files: dict
    input_key: str | None
    scene_pairs_output: Path | None = None


class PlayerHost:
    def _player_client(self):
        token = getattr(self._process, "pipe_token", None)
        if token is not None:
            if self._client is PlayerClient:
                return self._client(self._process.pid, pipe_token=token)
            try:
                inspect.signature(self._client).bind(
                    self._process.pid, pipe_token=token
                )
            except (TypeError, ValueError):
                pass
            else:
                return self._client(self._process.pid, pipe_token=token)
        return self._client(self._process.pid)

    def __init__(
        self,
        *,
        state=STATE,
        process=None,
        client=PlayerClient,
        version=None,
        resources: ResourceBridge,
        resource_context,
        records_directory=None,
        review_result=False,
        enable_battle_commands: bool = False,
        enable_diagnostics: bool = False,
        authenticate_host: bool = True,
    ):
        self.state = Path(state)
        self._review_result = review_result
        self.resources = resources
        self.resource_context = resource_context
        self.layout = ResourceLayout(self.state)
        self._resource_use = None
        self.version = version
        self._process = (
            process
            if process is not None
            else PlayerProcess(
                state,
                runtime_directory=self.layout.runtime,
                launches_directory=self.layout.launches,
                records_directory=records_directory,
                enable_battle_commands=enable_battle_commands,
                enable_diagnostics=enable_diagnostics,
                authenticate_host=authenticate_host,
            )
        )
        self._client = client
        self._lock = threading.RLock()
        self._last = {"state": "stopped"}
        self._generation = None
        self._fixed_context = None
        self._store_id = None
        self._resource_root = None
        self._files = {}
        self._connections = {}
        self._ready = {}
        self._staged = None
        self._active_preparation = None
        self._operation = None
        self._uncertain = None
        self._expected_start = None
        self._verification_due = False
        self._pipe_busy_since = None
        self._cancel_start = threading.Event()

    @property
    def running(self):
        return self._process.running

    @property
    def active_run_directory(self):
        return self._process.directory if self.running else None

    def cancel_start(self):
        self._cancel_start.set()

    def reset_start(self):
        self._cancel_start.clear()

    @property
    def start_cancelled(self):
        return self._cancel_start.is_set()

    def _check_cancelled(self):
        if self.start_cancelled:
            raise TaskCancelled("启动请求已取消，Player 不会随后启动")

    def snapshot(self):
        # Cache replacement is atomic; this reader never waits behind a pipe call.
        return copy.deepcopy(
            {
                **self._last,
                "launch_id": self._generation or self._last.get("launch_id"),
                "host_operation": self._operation,
                "active_session": self._last.get("session")
                if self._active_preparation is not None and self._expected_start is None
                else None,
                "connection_uncertain": self._uncertain is not None,
            }
        )

    def _context(self):
        context = self.resource_context()
        if self._fixed_context is not None and context[:3] != self._fixed_context[:3]:
            self._connections.clear()
            self._ready.clear()
            raise ValueError("材料或目录身份已变化，请重新初始化 Player")
        return context

    def _invalidate(self):
        if self._resource_use is not None:
            self._resource_use.close()
            self._resource_use = None
        self._generation = None
        self._fixed_context = None
        self._store_id = None
        self._resource_root = None
        self._files.clear()
        self._connections.clear()
        self._ready.clear()
        self._staged = None
        self._active_preparation = None
        self._operation = None
        self._uncertain = None
        self._expected_start = None
        self._verification_due = False
        self._pipe_busy_since = None

    def _accept_status(self, status):
        self._last = copy.deepcopy(status)
        state = status.get("state")
        if self._expected_start is not None:
            session, digest = self._expected_start
            if (
                status.get("session", 0) > session
                and status.get("snapshot_sha256") == digest
            ):
                self._expected_start = None
                if self._uncertain == "start":
                    self._uncertain = None
        if state == PlayerState.EnvironmentReady and self._expected_start is None:
            self._active_preparation = None
            if self._operation == "end":
                self._operation = None
                if self._uncertain == "end":
                    self._uncertain = None
        elif state in (PlayerState.Ready, PlayerState.Running):
            if self._operation in ("start", "restart"):
                self._operation = None
        elif state == PlayerState.Cleaning and self._uncertain in ("end", "restart"):
            self._uncertain = None

    def _observe(self, *, waiting_for_environment=False):
        if not self.running:
            return self.snapshot()
        code = self._process.exit_code()
        if code is not None:
            pid = self._process.pid
            generation = self._generation
            self._process.release()
            self._invalidate()
            self._last = {
                "state": "stopped",
                "exit_code": code,
                "pid": pid,
                "launch_id": generation,
            }
            return self.snapshot()
        try:
            status = self._player_client().get_status()
        except OSError as error:
            if self._last.get("state") == "starting":
                return self.snapshot()
            if getattr(error, "winerror", None) == 231:
                # Unity loads public tables on the same thread that serves the pipe.
                if waiting_for_environment:
                    return self.snapshot()
                if self._pipe_busy_since is None:
                    self._pipe_busy_since = time.monotonic()
                if time.monotonic() - self._pipe_busy_since < 3:
                    return self.snapshot()
            raise self.failure(
                "Player 状态通信失败：" + str(error),
                code="player.communication_failed",
                phase="status",
            ) from error
        self._pipe_busy_since = None
        self._accept_status(status)
        return self.snapshot()

    def _send(self, command, record=None):
        if not self.running or type(self._last.get("state")) is not int:
            raise RuntimeError("Player 尚未就绪，不能提交操作")
        try:
            result = self._player_client().send(
                command,
                self._last["session"],
                self._last["next_sequence"],
                Path(record) if record is not None else None,
            )
        except (OSError, ValueError) as error:
            self._uncertain = command
            raise self.failure(
                "Player 请求执行结果未知，不能自动重发：" + str(error),
                code="player.command_unknown",
                phase=command,
            ) from error
        self._accept_status(result)
        if result["result"] not in ("accepted", "ok"):
            raise self.failure(
                result.get("request_error") or "Player 拒绝操作",
                code="player." + result["result"],
                phase=command,
            )
        return self.snapshot()

    def require_idle(self, *, allow_stopped=False):
        with self._lock:
            status = self._observe()
            if self._uncertain is not None:
                raise self.failure(
                    "Player 接入或控制结果尚未确认，请重新初始化",
                    code="player.command_unknown",
                    phase="readiness",
                )
            if not self.running and not allow_stopped:
                raise RuntimeError("Player 已退出，请重新初始化")
            if self.running and status.get("state") != PlayerState.EnvironmentReady:
                raise RuntimeError("请先结束当前战斗并等待清理完成")
            return status

    def _deploy(self, record, *, incremental, scene_pairs_output=None, verifier=None):
        use = self.resources.retain_preparation(
            "player", record, runtime=True, records=False
        )
        try:
            result = self.resources.deploy(
                self.version,
                record,
                deployed_files=self._files,
                incremental=incremental,
                scene_pairs_output=scene_pairs_output,
                **({"verifier": verifier} if verifier is not None else {}),
            )
        except BaseException:
            use.close()
            raise
        previous = self._resource_use
        self._resource_use = use
        if previous is not None:
            previous.close()
        return result

    def stage(self, record, *, input_key=None, checkpoint=lambda: None):
        with self._lock:
            if self.running:
                raise RuntimeError("运行期间不能更换 Player 启动材料")
            self._staged = None
            checkpoint()
            context = self._context()
            record = Path(record).resolve(strict=True)
            _, inventory, digest = self.resources.preparation_details(record, context)
            output = None
            if self.version is not None and self.resources.needs_scene_pairs(
                self.version
            ):
                output = (
                    self.layout.staging
                    / "scene-pairs"
                    / f"{os.getpid()}-{uuid.uuid4().hex}.json"
                )
            result, metrics = self._deploy(
                record, incremental=False, scene_pairs_output=output
            )
            checkpoint()
            self._staged = StartupDeployment(
                record, digest, context, inventory, result["files"], input_key, output
            )
            return metrics

    def initialize(
        self, record, progress, *, checkpoint=lambda: None, on_launched=None
    ):
        with self._lock:
            self._check_cancelled()
            checkpoint()
            if self.running:
                status = self._observe()
                if self.running and status.get("state") not in (
                    PlayerState.EnvironmentReady,
                    PlayerState.Failed,
                ):
                    raise RuntimeError("请先结束当前战斗并等待清理完成")
                if self.running:
                    self.close(cancel_start=False)
            record = Path(record).resolve(strict=True)
            started = time.monotonic()
            context = self._context()
            digest = hashlib.sha256(record.read_bytes()).hexdigest()
            staged = self._staged
            if staged is None or (
                staged.record,
                staged.record_sha256,
                staged.context,
            ) != (record, digest, context):
                metrics = self.stage(record, checkpoint=checkpoint)
            else:
                metrics = {"copied_bytes": 0, "checked_bytes": 0, "new_files": 0}
            staged = self._staged
            output = staged.scene_pairs_output
            deployed_at = time.monotonic()
            try:
                self._check_cancelled()
                checkpoint()

                def check_start():
                    self._check_cancelled()
                    checkpoint()

                self._process.launch(None, progress, check_start)
                self._generation = self._process.directory.name
                self._last = {"state": "starting", "pid": self._process.pid}
                if on_launched is not None:
                    on_launched()
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    self._check_cancelled()
                    checkpoint()
                    status = self._observe(waiting_for_environment=True)
                    if status.get("state") == PlayerState.EnvironmentReady:
                        if output is not None:
                            self.resources.publish_scene_pairs(self.version, output)
                        self._fixed_context = context
                        self._store_id = staged.inventory["store_id"]
                        self._resource_root = Path(staged.inventory["resource_root"])
                        self._files = dict(staged.files)
                        self._verification_due = True
                        self._staged = None
                        self._register(
                            record, digest, context, input_key=staged.input_key
                        )
                        return {
                            **status,
                            "loading_seconds": {
                                "deployment": deployed_at - started,
                                "engine_initialization": time.monotonic() - deployed_at,
                                **metrics,
                            },
                        }
                    if status.get("state") in (PlayerState.Failed, "stopped"):
                        raise self.failure(
                            "Player 公共环境初始化失败：" + str(status),
                            code="player.initialization_failed",
                            phase="initialize_player",
                        )
                    time.sleep(0.05)
                raise TimeoutError("Player 公共环境初始化超过 120 秒")
            except BaseException:
                self._process.release()
                self._invalidate()
                self._last = {"state": "stopped"}
                raise
            finally:
                if output is not None:
                    os_path(output).unlink(missing_ok=True)
                    os_path(output.with_suffix(".json.tmp")).unlink(missing_ok=True)

    def _register(self, record, digest, context, *, input_key=None):
        data = json.loads(record.read_bytes())
        receipt = ConnectedPreparation(
            record, digest, self._generation, context, data.get("ready") is True
        )
        self._connections[record] = receipt
        if input_key is not None and receipt.complete:
            self._ready[input_key] = receipt
        return receipt

    def _valid_receipt(self, receipt):
        if (
            receipt is None
            or receipt.generation != self._generation
            or receipt.context != self._context()
        ):
            return False
        if not receipt.record.is_file():
            self.forget_preparations([receipt.record])
            return False
        if (
            hashlib.sha256(receipt.record.read_bytes()).hexdigest()
            != receipt.record_sha256
        ):
            self.forget_preparations([receipt.record])
            raise ValueError("已就绪准备记录发生变化，请重新准备")
        return True

    def is_connected(self, record):
        with self._lock:
            self.require_idle()
            receipt = self._connections.get(Path(record).resolve())
            return self.running and self._valid_receipt(receipt) and receipt.complete

    def find_ready(self, input_key):
        with self._lock:
            self.require_idle(allow_stopped=True)
            receipt = self._ready.get(input_key)
            if not self.running or not self._valid_receipt(receipt):
                return None
            receipt.record.touch()
            return {
                "prepared": str(receipt.record),
                "status": "ready",
                "reused": True,
                "loading_seconds": {
                    "copied_bytes": 0,
                    "resource_requests": 0,
                    "converted_files": 0,
                    "checked_bytes": 0,
                },
            }

    def connect(
        self,
        record,
        progress,
        *,
        input_key=None,
        checkpoint=lambda: None,
        verifier=None,
        on_deployed=lambda: None,
    ):
        with self._lock:
            self.require_idle(allow_stopped=True)
            if not self.running:
                metrics = self.stage(record, input_key=input_key, checkpoint=checkpoint)
                return {"status": "materials_ready", "loading_seconds": metrics}
            context = self._context()
            record = Path(record).resolve(strict=True)
            receipt = self._connections.get(record)
            if self._valid_receipt(receipt):
                if input_key is not None and receipt.complete:
                    self._ready[input_key] = receipt
                return {
                    "status": "ready" if receipt.complete else "partial",
                    "loading_seconds": {
                        "copied_bytes": 0,
                        "resource_requests": 0,
                        "checked_bytes": 0,
                    },
                }
            checkpoint()
            data, inventory, digest = self.resources.preparation_details(
                record, context
            )
            if inventory["store_id"] != self._store_id:
                raise ValueError("转换库存与当前 Player 不同，请重新初始化 Player")
            progress("正在校验与部署资源")
            started = time.monotonic()
            result, metrics = self._deploy(record, incremental=True, verifier=verifier)
            deployment = time.monotonic() - started
            files = (
                json.loads(result["delta"].read_bytes())["files"]
                if result["delta"]
                else []
            )
            checkpoint()
            on_deployed()
            progress("正在接入 Player")
            started = time.monotonic()
            if files:
                self._send("resources", result["delta"])
                self._files.update({row["path"]: row["sha256"] for row in files})
            receipt = self._register(record, digest, context, input_key=input_key)
            if (
                self._verification_due
                and receipt.complete
                and data.get("strategy") == "theme"
                and self._last.get("state") == PlayerState.EnvironmentReady
            ):
                self._verification_due = False
                self.resources.mark_verified(self._resource_root)
            checkpoint()
            return {
                "status": "ready" if receipt.complete else "partial",
                "loading_seconds": {
                    **metrics,
                    "deployment": deployment,
                    "resource_connection": time.monotonic() - started,
                    "resource_requests": int(bool(files)),
                },
            }

    def start(
        self,
        record,
        *,
        run=None,
        use_record=False,
        axis=None,
        checkpoint=lambda: None,
        screen_input=None,
    ):
        with self._lock:
            self.require_idle()
            record = Path(record).resolve(strict=True)
            receipt = self._connections.get(record)
            if not self._valid_receipt(receipt) or not receipt.complete:
                raise ValueError("本场资源尚未被当前 Player 确认接入")
            data = json.loads(record.read_bytes())
            if data.get("schema") != "arkrogue-prepared-battle-v1":
                raise ValueError("开战必须提供完整单场准备记录")
            path = record
            if screen_input is not None:
                if (
                    axis is not None
                    or run is not None
                    or use_record
                    or os.environ.get("ARKROGUE_EXPERIMENT") != "1"
                    or os.environ.get("ARKROGUE_HEADLESS") != "1"
                ):
                    raise ValueError(
                        "Seed variants are for fresh experiment sessions only"
                    )
                from .experiment_seed import bind_seed

                path, data = bind_seed(self.active_run_directory, data, screen_input)
            if axis is not None:
                from .axis import ATTEMPT_ID

                if (
                    run is not None
                    or use_record
                    or ATTEMPT_ID.fullmatch(axis.get("attempt_id", "")) is None
                ):
                    raise ValueError("作战轴必须使用独立的尝试身份")
                path = (
                    self.state / "cache/session-starts" / (axis["attempt_id"] + ".json")
                )
                atomic_json(
                    path,
                    {
                        "schema": "arkrogue-session-start-v2",
                        "prepared": str(record),
                        "axis": {**axis, "input_sha256": data["snapshot_sha256"]},
                    },
                )
            elif run is not None:
                from .operation_records import record_key

                snapshot = Path(data["snapshot"])
                if not snapshot.is_absolute():
                    snapshot = record.parent / snapshot
                path = (
                    self.state
                    / "cache/session-starts"
                    / (
                        record_key(
                            run,
                            json.loads(snapshot.read_bytes())["stage"]["id"],
                        )
                        + ".json"
                    )
                )
                atomic_json(
                    path,
                    {
                        "schema": "arkrogue-session-start-v1",
                        "prepared": str(record),
                        "run": copy.deepcopy(run),
                        "use_record": use_record,
                    },
                )
            self._check_cancelled()
            checkpoint()
            self._active_preparation = record
            self._operation = "start"
            self._expected_start = (self._last["session"], data["snapshot_sha256"])
            try:
                return self._send("start", path)
            except BaseException:
                if self._uncertain != "start":
                    self._active_preparation = None
                    self._expected_start = None
                    self._operation = None
                raise

    def control(self, command):
        if command not in {
            "end",
            "restart",
            "quit",
            "confirm_failure",
            "save_record",
            "discard_record",
        }:
            raise ValueError("不支持的 Player 操作")
        with self._lock:
            self._observe()
            if self._uncertain is not None:
                raise self.failure(
                    "上次 Player 请求结果未知，不能提交新的变更",
                    code="player.command_unknown",
                    phase=command,
                )
            if (
                self._operation == command
                and self._last.get("state") == PlayerState.Cleaning
            ):
                return self.snapshot()
            previous = self._operation
            if command in {"end", "restart", "quit"}:
                self._operation = command
            try:
                return self._send(command)
            except BaseException:
                if self._uncertain is None:
                    self._operation = previous
                raise

    def _confirm_failure_if_ready(self):
        if self._uncertain is not None or not self._last.get(
            "failure_confirmation_ready"
        ):
            return
        try:
            self._send("confirm_failure")
        except DomainError as error:
            # The window can advance the same panel while the pipe request is in flight.
            if error.code != "player.invalid_state":
                raise

    def refresh(self, *, confirm_failure=False):
        with self._lock:
            self._observe()
            if confirm_failure:
                self._confirm_failure_if_ready()
            if self._verification_due and self._last.get("state") in (
                PlayerState.Ready,
                PlayerState.Running,
            ):
                self._verification_due = False
                self.resources.mark_verified(self._resource_root)
            if (
                self._uncertain is None
                and self._last.get("state") == PlayerState.Finished
                and self._last.get("presentation_complete")
                and (
                    not self._review_result
                    or self._last.get("phase") != "await_result_confirmation"
                )
                and self._last.get("record_decision")
                in {"saved", "discarded", "unavailable"}
                and self._operation not in {"end", "restart", "quit"}
            ):
                self._operation = "end"
                self._send("end")
            return self.snapshot()

    def protected_preparations(self):
        with self._lock:
            return (
                [self._active_preparation]
                if self._active_preparation is not None
                else []
            )

    def forget_preparations(self, records):
        with self._lock:
            removed = {Path(record).resolve() for record in records}
            self._connections = {
                key: value
                for key, value in self._connections.items()
                if key not in removed
            }
            self._ready = {
                key: value
                for key, value in self._ready.items()
                if value.record not in removed
            }

    def failure(self, message, *, code, phase):
        log = self.layout.runtime / "arkrogue-startup.log"
        native_reason = None
        started_ns = self._process.started_ns
        if started_ns is not None:
            try:
                if log.stat().st_mtime_ns >= started_ns:
                    with log.open("rb") as stream:
                        stream.seek(max(0, log.stat().st_size - 65536))
                        lines = (
                            stream.read().decode("utf-8", errors="replace").splitlines()
                        )
                    native_reason = next(
                        (
                            line
                            for line in reversed(lines)
                            if line.startswith("battle_error=")
                        ),
                        None,
                    )
            except OSError:
                pass
        return DomainError(
            message + ("；" + native_reason if native_reason else ""),
            code=code,
            phase=phase,
            context=f"launch={self._process.directory}; native_log={log}",
            recovery="处理错误原因后重新初始化 Player；原始诊断见详情中的日志位置。",
        )

    def close(self, *, cancel_start=True):
        if cancel_start:
            self.cancel_start()
        with self._lock:
            try:
                deadline = time.monotonic() + 60
                while self.running and time.monotonic() < deadline:
                    if self._operation == "quit":
                        if self._process.wait(250):
                            self._observe()
                        continue
                    self._observe()
                    state = self._last.get("state")
                    if not self.running:
                        break
                    if self._last.get("failure_confirmation_ready"):
                        self._confirm_failure_if_ready()
                    elif (
                        state == PlayerState.Finished
                        and self._last.get("record_decision") == "pending"
                    ):
                        self._send("discard_record")
                    elif state in (PlayerState.EnvironmentReady, PlayerState.Failed):
                        self._operation = "quit"
                        self._send("quit")
                    elif self._operation != "end" and (
                        state in (PlayerState.Ready, PlayerState.Running)
                        or state == PlayerState.Finished
                        and self._last.get("presentation_complete")
                        and self._last.get("record_decision")
                        in {"saved", "discarded", "unavailable"}
                    ):
                        self._operation = "end"
                        self._send("end")
                    time.sleep(0.25)
                if self.running:
                    raise TimeoutError("Player 未在 60 秒内正常退出，已终止本项目进程")
            finally:
                self._process.release()
                self._invalidate()
                self._last = {"state": "stopped"}
