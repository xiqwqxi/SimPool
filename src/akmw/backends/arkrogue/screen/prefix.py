"""Optional conservative screening of later variants of an already failed script."""

import hashlib
import threading

from .spec import encode


def prefixes(task):
    """Hash exact inputs plus commands up to the next possible difference."""
    plan = task["plan"]
    context = {
        "plan": {k: v for k, v in plan.items() if k != "actions"},
        "horizon": task["horizon"],
        "stop_when": task["stop_when"],
        "decide_at": task["decide_at"],
    }
    cursor = hashlib.sha256(encode(context).encode())
    for action in plan["actions"]:
        yield cursor.digest(), action["at"]
        cursor.update(b"\n")
        cursor.update(encode(action).encode())
    yield cursor.digest(), task["horizon"] + 1


def origin(ticket, result):
    if (
        result["status"] not in ("lost", "rejected", "stopped")
        or ticket["task"]["decide_at"]
        or result["submitted"] != result["witnessed"]
    ):
        return None
    if (
        result["status"] == "rejected"
        and sum(a["at"] == result["frame"] for a in ticket["task"]["plan"]["actions"]) > 1
    ):
        # A rejection may follow a partially applied same-frame sequence.
        return None
    if result["status"] == "stopped" and result["stop"]["kind"] not in (
        "enemy_exit",
        "unit_left",
        "gate",
    ):
        return None
    return dict(
        id=ticket["id"],
        index=ticket["index"],
        attempt=ticket["token"],
        status=result["status"],
        through=result["frame"],
    )


class PrefixIndex:
    """Only lower-cost exclusions. A skipped candidate has no simulated result."""

    def __init__(self):
        self.by_key = {}
        self.lock = threading.Lock()

    def add(self, ticket, result):
        proof = origin(ticket, result)
        if not proof:
            return None
        key = next(k for k, boundary in prefixes(ticket["task"]) if boundary > proof["through"])
        with self.lock:
            previous = self.by_key.get(key)
            if previous is None or proof["through"] < previous["through"]:
                self.by_key[key] = proof
        return key, proof

    def match(self, task):
        if task["decide_at"]:
            return None
        with self.lock:
            for key, next_action in prefixes(task):
                if (proof := self.by_key.get(key)) and proof["through"] < next_action:
                    return proof
        return None

    @classmethod
    def rebuild(cls, rows):
        """Reconstruct only from checked, older worker receipts. Never chain exclusions."""
        index = cls()
        sources = {}
        for ticket, result in rows:
            if result["status"] == "pruned":
                source = result["source"]
                stored = sources.get(source["index"])
                if (
                    not stored
                    or source != stored[1]
                    or not any(
                        key == stored[0] and boundary > source["through"]
                        for key, boundary in prefixes(ticket["task"])
                    )
                ):
                    raise ValueError("Invalid screen prefix exclusion")
            elif stored := index.add(ticket, result):
                sources[ticket["index"]] = stored
        return index
