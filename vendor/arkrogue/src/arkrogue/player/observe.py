"""从独立的本机接口查询 Player 或按游标订阅战斗事件。"""

import time

from arkrogue.core.contracts import validate

from .control import _call_pipe
from .protocol import OBSERVATION_SCHEMA


class ObservationError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ObserverClient:
    """Read a single Player's snapshots and ordered events without a control lease."""

    def __init__(self, pid: int, transport=_call_pipe):
        if type(pid) is not int or pid <= 0:
            raise ValueError("Player pid 必须为正整数")
        self.pid = pid
        self._pipe = rf"\\.\pipe\ArkRogueObserve.{pid}"
        self._transport = transport
        self._stream_id = None

    def _request(self, message: str, kind: str) -> dict:
        response = self._transport(self._pipe, message)
        if response.get("schema") != OBSERVATION_SCHEMA:
            raise ObservationError("schema_mismatch")
        validate(
            "player/observation.schema.json",
            response,
            code="player.observation_invalid",
        )
        if response["pid"] != self.pid:
            raise ObservationError("pid_mismatch")
        if self._stream_id is not None and response["stream_id"] != self._stream_id:
            raise ObservationError("stream_changed")
        self._stream_id = response["stream_id"]
        if response["kind"] == "error":
            raise ObservationError(response["code"])
        if response["kind"] != kind:
            raise ObservationError("unexpected_response")
        return response

    def snapshot(self) -> dict:
        return self._request("snapshot\n", "snapshot")

    def units(self, collection: str, offset: int = 0) -> dict:
        if collection not in ("character", "enemy"):
            raise ValueError("单位集合须为 character 或 enemy")
        if type(offset) is not int or not 0 <= offset < 2**31:
            raise ValueError("单位分页偏移无效")
        return self._request(f"units {collection} {offset}\n", "units")

    def waves(self) -> dict:
        return self._request("waves\n", "waves")

    def events(self, after: int = 0) -> dict:
        if type(after) is not int or not 0 <= after < 2**64:
            raise ValueError("观察游标无效")
        page = self._request(f"events {after}\n", "events")
        cursor = after
        if page["gap"]:
            cursor = page["oldest_sequence"] - 1
            if cursor <= after:
                raise ObservationError("invalid_event_page")
        for event in page["events"]:
            cursor += 1
            if event["sequence"] != cursor:
                raise ObservationError("invalid_event_page")
        if (
            page["next_cursor"] != cursor
            or cursor > page["latest_sequence"]
            or (not page["events"] and cursor < page["latest_sequence"])
        ):
            raise ObservationError("invalid_event_page")
        return page

    def subscribe(self, after: int = 0, *, poll_interval: float = 0.25):
        """Yield pages with events, including the gap flag when older events were evicted."""
        while True:
            page = self.events(after)
            after = page["next_cursor"]
            if page["events"] or page["gap"]:
                yield page
            if after == page["latest_sequence"]:
                time.sleep(poll_interval)
