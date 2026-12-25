"""Unified local client for one independent Player process."""

from pathlib import Path
from threading import Lock

from .control import PlayerClient
from .dev_control import BattleDevClient
from .observe import ObserverClient


class BattleSessionClient:
    def __init__(self, pid):
        self.control = PlayerClient(pid)
        self.observer = ObserverClient(pid)
        self.battle = BattleDevClient(pid)
        self._lock = Lock()

    def status(self):
        return self.control.get_status()

    def _send(self, command, record=None):
        with self._lock:
            status = self.status()
            reply = self.control.send(
                command,
                status["session"],
                status["next_sequence"],
                Path(record) if record is not None else None,
            )
            if reply["result"] not in {"ok", "accepted"}:
                raise RuntimeError(reply.get("request_error") or reply["result"])
            return reply

    def start(self, record):
        return self._send("start", record)

    def resources(self, delta):
        return self._send("resources", delta)

    def end(self):
        return self._send("end")

    def restart(self):
        return self._send("restart")

    def quit(self):
        return self._send("quit")

    def snapshot(self):
        return self.observer.snapshot()

    def units(self, kind, offset=0):
        return self.observer.units(kind, offset=offset)

    def waves(self):
        return self.observer.waves()

    def events(self, after=0):
        return self.observer.events(after=after)

    def map(self):
        return self.battle.map()

    def state(self):
        return self.battle.state()

    def pause(self):
        return self.battle.pause()

    def resume(self):
        return self.battle.resume()

    def speed(self, level):
        return self.battle.speed(level)

    def step(self, **options):
        return self.battle.step(**options)

    def deploy(self, target, row, col, direction, **options):
        return self.battle.deploy(target, row, col, direction, **options)

    def skill(self, target, **options):
        return self.battle.skill(target, **options)

    def withdraw(self, target, **options):
        return self.battle.withdraw(target, **options)

    def wait_until(self, expr, **options):
        return self.battle.wait_until(expr, **options)

    def diagnostics(self, after=0):
        return self.battle.diagnostics(after)
