"""Inspect anonymized HA exports without replaying historical grid residuals as loads."""
import argparse
import csv
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path


def read_history(paths, aliases):
    """Preserve source order for ties. Never infer a timezone or fill missing data."""
    events = []
    for path in paths:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            if not {"entity_id", "state", "last_changed"} <= set(rows.fieldnames or ()):
                raise ValueError(f"{path.name}: expected HA history columns")
            for row in rows:
                key = aliases.get(row["entity_id"])
                if not key:
                    continue
                stamp = datetime.fromisoformat(row["last_changed"])
                if stamp.tzinfo is None:
                    raise ValueError("History requires timezone-aware timestamps")
                try:
                    value = float(row["state"])
                    if not isfinite(value):
                        value = None
                except (TypeError, ValueError):
                    value = None
                events.append((stamp.astimezone(timezone.utc), key, value))
    return sorted(events, key=lambda event: event[0])


def reconstruct(events, skew):
    latest = {}
    previous_counter = None
    resets = 0
    bounds = []
    for stamp, key, value in events:
        latest[key] = (stamp, value)
        if key == "counter":
            if value is not None and previous_counter is not None and value < previous_counter:
                resets += 1
            previous_counter = value
        if key != "grid":
            continue
        required = ("grid", "input", "output", "charge", "discharge", "mode")
        if any(name not in latest or latest[name][1] is None
               or (stamp - latest[name][0]).total_seconds() > skew for name in required):
            bounds.append((stamp, None, None))
            continue
        values = {name: latest[name][1] for name in required}
        if (values["mode"] not in (1, 2) or min(values["input"], values["output"],
                values["charge"], values["discharge"]) < 0
                or min(values["input"], values["output"]) > 10):
            bounds.append((stamp, None, None))
            continue
        confirmed = values["charge"] if values["mode"] == 1 else -values["discharge"]
        bounds.append((stamp, value + values["input"] - values["output"], confirmed))
    return bounds, resets


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    for name in ("grid", "input", "output", "charge", "discharge", "mode", "counter"):
        parser.add_argument("--" + name, default=name, help="Anonymized entity alias")
    parser.add_argument("--skew", type=float, default=12)
    args = parser.parse_args()
    aliases = {getattr(args, name): name for name in
               ("grid", "input", "output", "charge", "discharge", "mode", "counter")}
    samples, resets = reconstruct(read_history(args.files, aliases), args.skew)
    print("utc,estimated_surplus_w,confirmed_limit_w")
    for stamp, surplus, limit in samples:
        print(stamp.isoformat(), surplus if surplus is not None else "",
              limit if limit is not None else "", sep=",")
    import sys
    print(f"Counter decreases: {resets}", file=sys.stderr)
