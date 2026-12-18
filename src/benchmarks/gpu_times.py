"""Summarize paired Intel u_trace compute timestamps, one context per CSV."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import median


def summarize(stream):
    events = csv.reader(stream)
    header = next(events, [])
    if header[:4] != ["frame", "batch", "time_ns", "event"]:
        raise ValueError("Expected Mesa print_csv trace")
    pending = {}
    timings = defaultdict(list)
    for row in events:
        frame, batch, ns, event = row[:4]
        for kind in ("compute", "compute_indirect"):
            key = frame, batch, kind
            if event == "intel_begin_" + kind:
                if key in pending:
                    raise ValueError("Overlapping compute timestamps")
                pending[key] = int(ns)
            elif event == "intel_end_" + kind:
                start = pending.pop(key, None)
                if start is None or int(ns) < start:
                    raise ValueError("Invalid compute timestamp pair")
                timings[kind].append((int(ns) - start) / 1e6)
    if pending or not timings:
        raise ValueError("Incomplete or empty compute trace")
    return {
        kind: dict(samples=len(ms), total_ms=sum(ms), median_ms=median(ms), max_ms=max(ms))
        for kind, ms in timings.items()
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    for path in parser.parse_args().files:
        with path.open() as stream:
            print(json.dumps({str(path): summarize(stream)}))
