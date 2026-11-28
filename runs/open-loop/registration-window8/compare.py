"""Compare the four archived B=8 Registration runs. No RPCs or protocol execution.

Run with Python 3.9+. Only a single validated attempt is accepted for each cell.
All outputs are derived CSV files in this script's directory. The admission rate
uses the first observed evidence of admission, including reconciled orders.
Completion, rejection, and latency use the measurement-arrival cohort.
"""
import csv
import hashlib
import json
import os
import statistics
import tempfile
from collections import Counter, defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parent
RATES = ("0.30", "1.60")
REASONS = ("quota", "client_window", "node_window", "mixed_node", "aion_busy",
           "certificate_400", "certificate_other", "other")


def read_json(path):
    with path.open() as source:
        return json.load(source)


def write_csv(path, records):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, newline="") as output:
        writer = csv.DictWriter(output, fieldnames=records[0].keys())
        writer.writeheader()
        writer.writerows(records)
    os.replace(output.name, path)


def reject_cause(event):
    if event.get("evidence") == "client_observed_closed_round":
        return "client_window"
    detail = event.get("detail", "").lower()
    if "certify packet time:" in detail:
        if "aion origin is busy" in detail:
            return "aion_busy"
        if "http 400" in detail:
            return "certificate_400"
        return "certificate_other"
    quota = "node admission capacity is exhausted" in detail
    closed = "round is not open" in detail or "round already sealed" in detail
    if quota and closed:
        return "mixed_node"
    if quota:
        return "quota"
    if closed:
        return "node_window"
    return "other"


def round_table(events, orders, window, load, start, stop):
    """Bound the first instant that peer 1 served each open round to clients.

    A round-tagged submission proves an open snapshot somewhere between the
    initial lookup and its response. A negative preflight entirely between two
    consecutive rounds tightens the lower bound of the later opening. The
    first round was open before measurement setup finished. Do not extrapolate
    over an unobserved round, the first left-censored round, or the final round.
    """
    rpc = {e["order_id"]: e["t"] for e in events if e["kind"] == "rpc"}
    probes = defaultdict(dict)
    closed = []
    by_id = {}
    for e in events:
        if e["kind"] not in {"rejected", "uncertain", "accepted"}:
            continue
        i = e["order_id"]
        if e.get("evidence") == "client_observed_closed_round":
            closed.append((rpc[i], e["t"]))
        elif "round" in e:
            number = e["round"]
            by_id[i] = number
            probes[number].setdefault(i, (rpc[i], e["t"]))

    accepted = Counter(by_id[int(o["order_id"])] for o in orders if o["admission_s"])
    openings = {}
    for r, group in sorted(probes.items()):
        pairs = list(group.values())
        lower = None
        upper = min(end for _, end in pairs)
        if r == 1:
            upper = min(upper, 0.0)
        elif r - 1 in probes:
            previous = list(probes[r - 1].values())
            # Even without a negative probe, the previous open snapshot had to
            # occur after its initial RPC and before the current round opened.
            lower = max(t for t, _ in previous)
            previous_response = max(end for _, end in previous)
            current_rpc = min(t for t, _ in pairs)
            for t, end in closed:
                if previous_response <= t <= end <= current_rpc:
                    lower = max(lower, t)
        if lower is not None and lower > upper:
            raise ValueError(f"contradictory bounds for round {r}")
        openings[r] = (lower, upper)

    rows = []
    for r, (lower, upper) in openings.items():
        next_lower, next_upper = openings.get(r + 1, (None, None))
        whole = (lower is not None and next_lower is not None and
                 start <= lower and next_upper < stop)
        rows.append(dict(window_blocks=window, offered_load=load, round=r,
                         open_lower_s=lower, open_upper_s=upper,
                         next_open_lower_s=next_lower, next_open_upper_s=next_upper,
                         complete_measurement_cycle=int(whole),
                         unique_admitted=accepted[r]))
    return rows


def cycle_stats(rows):
    whole = [r for r in rows if r["complete_measurement_cycle"]]
    if not whole:
        raise ValueError("no complete measurement cycle")
    # Shared internal endpoints cancel within a series of consecutive cycles.
    chunks = []
    for row in whole:
        if not chunks or chunks[-1][-1]["round"] + 1 != row["round"]:
            chunks.append([])
        chunks[-1].append(row)
    n = len(whole)
    lo = sum(c[-1]["next_open_lower_s"] - c[0]["open_upper_s"] for c in chunks) / n
    hi = sum(c[-1]["next_open_upper_s"] - c[0]["open_lower_s"] for c in chunks) / n
    counts = [r["unique_admitted"] for r in whole]
    return dict(complete_cycles=n, mean_cycle_lower_s=lo, mean_cycle_upper_s=hi,
                mean_unique_admitted_per_round=statistics.mean(counts),
                min_unique_admitted_per_round=min(counts),
                max_unique_admitted_per_round=max(counts))


def summarize(run, window, load):
    metrics = read_json(run / "metrics.json")
    cfg = read_json(run / "config.json")
    policy = read_json(run / "pinomarket" / "manifest.json")["policy"]
    trace = hashlib.sha256((run / "trace.csv").read_bytes()).hexdigest()
    if not (metrics["valid"] and metrics["run_status"] == "complete" and
            not metrics["errors"] and cfg["mode"] == "registered" and
            cfg["batch"] == 8 and cfg["rate"] == float(load) and
            policy["window_blocks"] == window and policy["nodes"] == 5 and
            cfg["trace_sha256"] == trace == metrics["trace_sha256"]):
        raise ValueError(f"incompatible run: {run}")
    with (run / "orders.csv").open(newline="") as f:
        orders = list(csv.DictReader(f))
    with (run / "events.jsonl").open() as f:
        events = [json.loads(line) for line in f]
    cohort = [r for r in orders if r["measurement_arrival"] == "1"]
    rejected = {e["order_id"]: e for e in events if e["kind"] == "rejected"}
    causes = Counter(reject_cause(rejected[int(r["order_id"])])
                     for r in cohort if r["outcome"] == "rejected")
    start = cfg["warmup_s"]
    duration = cfg["measurement_s"]
    stop = start + duration
    admits = sum(start <= float(o["admission_s"]) < stop for o in orders if o["admission_s"])
    if len(cohort) != metrics["planned"] or sum(causes.values()) != metrics["refused"]:
        raise ValueError(f"cohort/rejection reconciliation failed: {run}")
    rounds = round_table(events, orders, window, load, start, stop)
    row = dict(window_blocks=window, offered_load=load, batch=8,
               attempt=run.name, trace_sha256=trace, planned=metrics["planned"],
               window_admission_observations=admits, window_admissions_per_s=admits/duration,
               window_swaps=metrics["window_swaps"], evm_swaps_per_s=metrics["throughput"],
               cohort_swaps=metrics["cohort_swaps"], completion_fraction=metrics["completion_fraction"],
               mean_latency_s=metrics["mean_wait_s"], p50_latency_s=metrics["p50_wait_s"],
               p95_latency_s=metrics["p95_wait_s"], cohort_rejected=metrics["refused"],
               cohort_terminated=metrics["terminated"], cohort_pending=metrics["pending"],
               cohort_skipped=metrics["skipped"], cohort_reverted=metrics["reverted"],
               rejection_fraction=metrics["rejection_fraction"])
    row.update({f"rejected_{reason}": causes[reason] for reason in REASONS})
    row.update(cycle_stats(rounds))
    # Experimental identity includes the pinned business and node policy, not
    # random keys, host ports, or new market-specific EVM listing addresses.
    plan = {k: cfg[k] for k in ("warmup_s", "measurement_s", "drain_s", "repeat", "clients",
                                "chain_id", "gas_limit", "block_interval_s", "swap", "base_commit")}
    plan["policy"] = {k: v for k, v in policy.items() if k not in ("window_blocks", "evm_listing")}
    plan["environment"] = read_json(run / "environment.json")
    return row, rounds, plan


def select_run(location):
    candidates = [f.parent for f in location.glob("attempt-*/metrics.json")
                  if read_json(f).get("valid") is True]
    if len(candidates) != 1:
        raise ValueError(f"expected one validated attempt in {location}, found {len(candidates)}")
    return candidates[0]


def main():
    rows, rounds = [], []
    for load in RATES:
        plans = []
        for window, subdir in ((16, ROOT.parent / "matrix"), (8, ROOT / "results")):
            source = select_run(subdir / f"registered-B8-load{load}")
            row, details, plan = summarize(source, window, load)
            rows.append(row)
            rounds.extend(details)
            plans.append((plan, row["trace_sha256"]))
        if plans[0] != plans[1]:
            raise ValueError(f"paired configurations differ in additional settings at load {load}")
    write_csv(ROOT / "paired-results.csv", rows)
    write_csv(ROOT / "paired-rounds.csv", rounds)


if __name__ == "__main__":
    main()
