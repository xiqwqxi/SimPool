"""Compare verified frame streams across independent Player sessions."""

import hashlib
import json
from collections import defaultdict

from .trace import inspect_case


def frame_digests(path, through):
    """Preserve within-frame order. Replace process-specific UIDs by first-seen ordinal."""
    # Player writes UTF-8 JSONL. Keep the same JSON number parsing as the
    # in-memory branch journal, with one UTF-8 stream decoder and one JSON decoder per file.
    with path.open("r", encoding="utf-8-sig") as stream:
        return digest_rows(map(json.JSONDecoder().decode, stream), through)


def digest_rows(rows, through, *, mappings=None):
    """Supply fresh dictionaries to retain prefix identities for later branches."""
    identities, abilities, contexts = mappings if mappings is not None else ({}, {}, {})
    namespaces = (("ability_uid", abilities), ("context", contexts))
    hashes = defaultdict(hashlib.sha256)
    encode = json.JSONEncoder(sort_keys=True, separators=(",", ":")).encode
    for item in rows:
        if item["kind"] in ("start", "end") or item["frame"] > through:
            continue
        row = item.copy()
        for uid, side in (("uid", "side"), ("source_uid", "source_side")):
            if row.get(uid):
                key = (row[side], row[uid])
                row[uid] = identities.setdefault(key, len(identities) + 1)
        for key, lookup in namespaces:
            if row.get(key):
                row[key] = lookup.setdefault(row[key], len(lookup) + 1)
        hashes[row["frame"]].update((encode(row) + "\n").encode())
    return {t: h.hexdigest() for t, h in hashes.items()}


def compare_cases(left, right, through=None):
    cases = [inspect_case(d) for d in (left, right)]
    last = min(case["frame"] for case in cases)
    if through is None:
        through = last
    if not max(c["trace"]["first"] for c in cases) <= through <= last:
        raise ValueError("comparison outside shared window")
    records = [json.loads((d / "record.json").read_bytes()) for d in (left, right)]
    if records[0]["snapshot_sha256"] != records[1]["snapshot_sha256"]:
        raise ValueError("different frozen Player inputs")
    a, b = [frame_digests(d / "frames.jsonl", through) for d in (left, right)]
    changed = sorted(t for t in set(a) | set(b) if a.get(t) != b.get(t))
    return dict(
        through=through,
        matching_window=not changed,
        changed_frames=len(changed),
        first_difference=changed[0] if changed else None,
        last_difference=changed[-1] if changed else None,
        terminals=[dict(frame=c["frame"], outcome=c["outcome"]) for c in cases],
        first_differences=changed[:20],
    )
