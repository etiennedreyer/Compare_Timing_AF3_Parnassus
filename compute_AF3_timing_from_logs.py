#!/usr/bin/env python3
"""Extract and parse AF3 timing information from PanDA job log tarballs.

Iterates over JZ1..JZ9incl slices in logs/, extracts the 10 job-log tarballs
per slice (skipping ones already extracted), and parses PerfMonMTSvc summary
lines out of log.EVNTtoHITS (simul) and log.RAWtoALL (recon). Results are
written to a single YAML file.
"""

from __future__ import annotations

import argparse
import re
import tarfile
from pathlib import Path

import yaml

SLICES = [f"JZ{i}" for i in range(1, 9)] + ["JZ9incl"]

STEPS = {
    "simul": "log.EVNTtoHITS",
    "recon": "log.RAWtoALL",
}

FIELDS = [
    "Number of events processed:",
    "CPU usage per event [ms]:",
    "CPU utilization efficiency [%]:",
    "CPU Model:",
]

# Match "<field><whitespace><value>" anywhere on the line (lines usually have
# a timestamp + "PerfMonMTSvc INFO" prefix).
FIELD_RES = {
    f: re.compile(re.escape(f) + r"\s+(.+?)\s*$")
    for f in FIELDS
}


def find_slice_dir(logs_dir: Path, slice_name: str, step: str) -> Path | None:
    """Return the subdir of logs/ matching this slice + step, if any."""
    pattern = f"*_jj_{slice_name}.{step}.log.*"
    matches = sorted(logs_dir.glob(pattern))
    if not matches:
        return None
    if len(matches) > 1:
        print(f"  warning: multiple matches for {slice_name}/{step}, using {matches[0].name}")
    return matches[0]


def extract_tarball(tgz: Path) -> Path:
    """Extract tgz alongside itself into a sibling dir; return that dir.

    The dir name is the tgz filename with the trailing .tgz(.N) stripped.
    If the dir already exists, extraction is skipped.
    """
    name = tgz.name
    # strip a trailing ".N" like ".1" if present, then ".tgz"
    name = re.sub(r"\.\d+$", "", name)
    if name.endswith(".tgz"):
        name = name[:-4]
    out_dir = tgz.parent / name
    if out_dir.exists():
        return out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tgz, "r:gz") as tf:
        tf.extractall(out_dir)
    return out_dir


def parse_log(log_path: Path) -> dict:
    """Parse the target fields out of a log file."""
    found: dict[str, str] = {}
    try:
        with log_path.open("r", errors="replace") as f:
            for line in f:
                for field, regex in FIELD_RES.items():
                    if field in found:
                        continue
                    m = regex.search(line)
                    if m:
                        val = m.group(1).strip()
                        # try numeric conversion
                        try:
                            if "." in val:
                                found[field] = float(val)
                            else:
                                found[field] = int(val)
                        except ValueError:
                            found[field] = val
                if len(found) == len(FIELDS):
                    break
    except FileNotFoundError:
        pass
    return found


def find_log_in_extracted(extracted_dir: Path, log_name: str) -> Path | None:
    """The extracted PanDA tarball contains a `tarball_PandaJob_*` subdir
    holding the actual log files. Search for log_name inside."""
    for p in extracted_dir.rglob(log_name):
        return p
    return None


NEVENTS_FIELD = "Number of events processed:"
WEIGHTED_FIELDS = [
    "CPU usage per event [ms]:",
    "CPU utilization efficiency [%]:",
]


def weighted_average(entries: list[dict], label: str) -> dict | None:
    """Aggregate entries: sum events, weight other quantitative fields by events."""
    valid = [
        e for e in entries
        if isinstance(e.get(NEVENTS_FIELD), (int, float))
        and e.get(NEVENTS_FIELD) > 0
    ]
    if not valid:
        return None
    total_n = sum(e[NEVENTS_FIELD] for e in valid)
    agg: dict = {"job": label, NEVENTS_FIELD: total_n, "n_jobs": len(valid)}
    for field in WEIGHTED_FIELDS:
        contribs = [(e[field], e[NEVENTS_FIELD]) for e in valid
                    if isinstance(e.get(field), (int, float))]
        if not contribs:
            continue
        w_sum = sum(w for _, w in contribs)
        agg[field] = sum(v * w for v, w in contribs) / w_sum
    return agg


def process_slice_step(slice_dir: Path, step: str) -> list[dict]:
    log_name = STEPS[step]
    results: list[dict] = []
    tarballs = sorted(slice_dir.glob("log.*.job.log.tgz*"))
    for tgz in tarballs:
        try:
            extracted = extract_tarball(tgz)
        except (tarfile.TarError, OSError) as e:
            print(f"    failed to extract {tgz.name}: {e}")
            continue
        log_path = find_log_in_extracted(extracted, log_name)
        entry: dict = {"job": tgz.name}
        if log_path is None:
            entry["error"] = f"{log_name} not found"
        else:
            entry.update(parse_log(log_path))
        results.append(entry)

    # Aggregates
    def with_vendor(vendor: str) -> list[dict]:
        return [e for e in results
                if isinstance(e.get("CPU Model:"), str)
                and vendor.lower() in e["CPU Model:"].lower()]

    for label, subset in [
        ("average", results),
        ("average (Intel)", with_vendor("Intel")),
        ("average (AMD)", with_vendor("AMD")),
    ]:
        agg = weighted_average(subset, label)
        if agg is not None:
            results.append(agg)
    return results


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--logs-dir", type=Path,
                    default=Path(__file__).resolve().parent / "logs")
    ap.add_argument("-o", "--output", type=Path,
                    default=Path(__file__).resolve().parent / "AF3_timing.yaml")
    args = ap.parse_args()

    all_results: dict = {}
    for slice_name in SLICES:
        print(f"{slice_name}:")
        slice_results: dict = {}
        for step in STEPS:
            slice_dir = find_slice_dir(args.logs_dir, slice_name, step)
            if slice_dir is None:
                print(f"  {step}: no log directory found")
                continue
            print(f"  {step}: {slice_dir.name}")
            slice_results[step] = process_slice_step(slice_dir, step)
        all_results[slice_name] = slice_results

    with args.output.open("w") as f:
        yaml.safe_dump(all_results, f, sort_keys=False, default_flow_style=False)
    print(f"\nWrote results to {args.output}")


if __name__ == "__main__":
    main()
