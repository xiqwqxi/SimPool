"""Report measured screening work separately from pruning and controller downtime."""

from collections import Counter, defaultdict
from math import ceil, fsum, isfinite
from statistics import median


def coverage(intervals):
    """Union of successful claim-to-commit intervals. Parallel slots overlap."""
    end = None
    total = 0.0
    for start, finish in sorted(intervals):
        if finish <= start:
            return None  # Clock moved. Do not report a rate.
        if end is None or start >= end:
            total += finish - start
        elif finish > end:
            total += finish - end
        end = finish if end is None else max(end, finish)
    return total or None


def worker_time(total, drive):
    """Worker durations are additive across slots, unlike wall time."""
    other = total - drive
    return dict(
        total_s=round(total, 4),
        drive_s=round(drive, 4),
        other_s=round(other, 4),
        other_pct=round(100 * other / total, 2) if total else None,
    )


def report(rows):
    stages = defaultdict(list)
    counts = Counter()
    slots = set()
    workers = set()
    intervals = []
    for ticket, result in rows:
        if result["status"] not in ("won", "lost", "stopped", "rejected", "horizon"):
            continue
        if (ticket["token"], ticket["slot"]) != (result["attempt"], result["slot"]):
            raise ValueError("Timing receipt does not match its claim")
        start, finish = ticket["started"], ticket["finished"]
        seconds = result["seconds"]
        drive = result["drive_seconds"]
        if not 0 <= drive <= seconds or not isfinite(seconds):
            raise ValueError("Invalid battle timing")
        stages[result["stage"]].append((result["trace"]["counts"]["frame"], seconds, drive))
        counts[result["status"]] += 1
        intervals.append((start, finish))
        slots.add(ticket["slot"])
        workers.add(ticket["worker"])

    per_stage = {}
    total_s = drive_s = 0.0
    for stage, cases in sorted(stages.items()):
        frames, seconds, drive = zip(*cases, strict=True)
        other = [s - d for s, d in zip(seconds, drive, strict=True)]
        stage_total, stage_drive = fsum(seconds), fsum(drive)
        total_s += stage_total
        drive_s += stage_drive
        per_stage[stage] = dict(
            battles=len(cases),
            frames=sum(frames),
            worker_time=worker_time(stage_total, stage_drive),
            worker_p50_s=round(median(seconds), 4),
            worker_p95_s=round(sorted(seconds)[ceil(len(seconds) * 0.95) - 1], 4),
            drive_p50_s=round(median(drive), 4),
            other_p50_s=round(median(other), 4),
        )

    elapsed = coverage(intervals)
    return dict(
        battles=len(intervals),
        frames=sum(stage["frames"] for stage in per_stage.values()),
        counts=dict(counts),
        slots=len(slots),
        workers=len(workers),
        worker_time=worker_time(total_s, drive_s),
        active_seconds=round(elapsed, 3) if elapsed else None,
        battles_per_active_minute=round(60 * len(intervals) / elapsed, 3) if elapsed else None,
        stages=per_stage,
        certification_eligible=False,
    )
