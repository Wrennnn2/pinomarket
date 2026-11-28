#!/usr/bin/env python3
"""Reconcile open-loop observations using the host clock. Uses only the standard library."""
import argparse
import bisect
import csv
import hashlib
import json
import math
import statistics
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

from receipts import audit_receipts

MODES = ("direct", "registered", "shutter")
EXECUTION = ("swapped", "skipped", "reverted")
TERMINALS = EXECUTION + ("terminated",)
ORDER_KINDS = ("dispatch", "rpc", "accepted", "rejected", "uncertain", "decrypted") + TERMINALS
MEASURES = ("throughput", "mean_wait_s", "p50_wait_s", "p95_wait_s", "mean_batch_size",
            "full_batch_fraction", "rejection_fraction")


def csv_output(path, records, columns):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)


def mean(values):
    return statistics.mean(values) if values else None


def quantile(values, q):
    """Linear interpolation between adjacent ranks, matching numpy's default quantile."""
    if not values:
        return None
    index = q * (len(values) - 1)
    lower = math.floor(index)
    return values[lower] + (values[math.ceil(index)] - values[lower]) * (index-lower)


def finite(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def analyze_run(run_dir):
    root = Path(run_dir)
    metrics = {"run": root.name, "valid": False, "errors": []}
    try:
        _analyze(root, metrics)
    except (IndexError, TypeError, KeyError, ValueError, OSError, csv.Error) as error:
        metrics["errors"].append(str(error))
    if (root / "failure.txt").exists():
        metrics["errors"].append("driver failure, see failure.txt")
    metrics["valid"] = not metrics["errors"]
    (root / "metrics.json").write_text(json.dumps(metrics, indent=2, allow_nan=False) + "\n")
    return metrics


def _analyze(root, m):
    cfg = json.loads((root / "config.json").read_text())
    mode, batch_size, count = cfg["mode"], int(cfg["batch"]), int(cfg["count"])
    rate = finite(cfg["rate"])
    start, duration, drain = (finite(cfg.get(k, v)) for k, v in (
        ("warmup_s", 60), ("measurement_s", 180), ("drain_s", 180)))
    stop, deadline = start + duration, start + duration + drain
    if mode not in MODES or min(batch_size, count, duration, rate) <= 0 or min(start, drain) < 0:
        raise ValueError("invalid config")
    m.update(mode=mode, batch=batch_size, rate=rate, repeat=cfg.get("repeat"), count=count,
             warmup_s=start, measurement_s=duration, drain_s=drain)
    errors = m["errors"]
    orders = {}
    with (root / "trace.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            order, planned = int(row["order_id"]), finite(row["planned_s"])
            if order in orders or not 0 <= planned < stop:
                errors.append(f"duplicate ID or invalid arrival for order {order}")
            orders[order] = dict(order_id=order, planned_s=planned)
    if set(orders) != set(range(count)):
        errors.append("trace IDs disagree with configured count")
    m["trace_sha256"] = hashlib.sha256((root / "trace.csv").read_bytes()).hexdigest()
    if cfg.get("trace_sha256", m["trace_sha256"]) != m["trace_sha256"]:
        errors.append("trace checksum differs from run configuration")
    observations = []
    with (root / "events.jsonl").open() as stream:
        for i, line in enumerate(stream, 1):
            try:
                e = json.loads(line)
                observations.append((finite(e["t"]), e))
            except (TypeError, ValueError, KeyError) as error:
                errors.append(f"events.jsonl line {i}: {error}")
    batches, queue, ends = {}, [], []
    evidence_by_batch = defaultdict(list)
    for t, e in sorted(observations, key=lambda item: item[0]):
        kind = e["kind"]
        if kind == "end":
            ends.append((t, e["run_status"]))
        elif kind == "queue":
            length = int(e["length"])
            if length < 0:
                errors.append(f"negative queue sample at {t}")
            queue.append((t, length))
        elif kind == "batch_evidence":
            evidence_by_batch[str(e["batch_id"])].append(e)
        elif kind == "batch":
            bid = str(e["batch_id"])
            members = [int(i) for i in e["members"]]
            providers = sorted(set(str(p).lower().removeprefix("0x") for p in e.get("providers", [])))
            if bid in batches:
                prior = batches[bid]
                if members != prior["members"]:
                    errors.append(f"batch {bid} has conflicting membership")
                if providers and prior["providers"] and providers != prior["providers"]:
                    errors.append(f"batch {bid} has conflicting providers")
                if not prior["providers"]:
                    prior["providers"] = providers
                continue
            if len(set(members)) != len(members) or len(members) > batch_size:
                errors.append(f"batch {bid} has duplicate members or exceeds configured cap")
            batches[bid] = dict(batch_id=bid, t=t, size=len(members), members=members, providers=providers,
                                tx_hashes=e.get("tx_hashes"))
            for oid in members:
                if oid not in orders:
                    errors.append(f"batch {bid} has untraced order {oid}")
                    continue
                row = orders[oid]
                row.setdefault("batch_ids", []).append(bid)
                if "batch_id" in row and mode != "shutter":
                    errors.append(f"order {oid} assigned multiple batches")
                if "batch_id" not in row:
                    row.update(batch_id=bid, batch=t)
        elif kind in ORDER_KINDS:
            oid = int(e["order_id"])
            if oid not in orders:
                errors.append(f"{kind} has untraced order {oid}")
                continue
            row = orders[oid]
            if kind not in row:
                row[kind] = t
                if kind == "accepted":
                    row["accepted_evidence"] = e.get("evidence", "")
                if kind in ("rejected", "uncertain", "skipped", "reverted", "terminated"):
                    row[kind + "_reason"] = e.get("reason", e.get("error", ""))
            if kind == "accepted" and not e.get("evidence", "").startswith("reconciled"):
                row.setdefault("ack", t)
            if kind in EXECUTION and e.get("batch_id") is not None:
                executed_in = str(e["batch_id"])
                if row.setdefault("execution_batch_id", executed_in) != executed_in:
                    errors.append(f"order {oid} has conflicting execution batch references")
            if e.get("tx_hash"):
                row["tx_hash"] = e["tx_hash"]
        elif kind != "sample":
            # Preserve extension events in JSONL. Metrics use the defined event types.
            continue
    if len(ends) != 1 or ends[-1][1] != "complete":
        errors.append("missing, duplicate or unsuccessful end event")
    m["run_status"] = ends[-1][1] if ends else "incomplete"
    last = ends[-1][0] if ends else max((t for t, _ in observations), default=0)
    cutoff = min(deadline, last)
    m["observation_end_s"] = cutoff
    if last < stop:
        errors.append("observation ended before measurement window closed")

    cohort, measured_batches = [], []
    for row in orders.values():
        oid, planned = row["order_id"], row["planned_s"]
        outcomes = [k for k in ("rejected",) + TERMINALS if k in row]
        if len(outcomes) > 1:
            errors.append(f"order {oid} has conflicting outcomes {outcomes}")
        outcome = min(outcomes, key=lambda k: row[k]) if outcomes else None
        if outcome in EXECUTION and "batch_id" not in row:
            errors.append(f"executed order {oid} missing from batch evidence")
        if "execution_batch_id" in row:
            if row["execution_batch_id"] not in row.get("batch_ids", []):
                errors.append(f"executed order {oid} belongs to a different batch")
            else:
                row["batch_id"] = row["execution_batch_id"]
        elif outcome in EXECUTION and len(row.get("batch_ids", [])) > 1:
            errors.append(f"executed order {oid} has no definitive native bid")
        if outcome == "rejected" and any(k in row for k in ("accepted", "batch")):
            errors.append(f"rejected order {oid} has admission evidence")
        if "rpc" not in row and any(k in row for k in ("accepted", "uncertain", "rejected", "batch") + TERMINALS):
            errors.append(f"order {oid} missing RPC submission event")
        if "rpc" in row and "dispatch" not in row:
            errors.append(f"order {oid} missing dispatch event")
        if any(row[k] < planned - 0.000001 for k in ORDER_KINDS if k in row):
            errors.append(f"order {oid} event precedes scheduled arrival")
        if "dispatch" in row:
            row["dispatch_lag_s"] = row["dispatch"] - planned
        if "rpc" in row:
            row["rpc_lag_s"] = row["rpc"] - planned
        row["measurement_arrival"] = int(start <= planned < stop)
        # A batch/settlement observation independently establishes prior admission.
        evidence = [row[k] for k in ("accepted", "batch", "decrypted") + EXECUTION if k in row]
        if evidence:
            row["admission_s"] = min(evidence)
        if outcome and row[outcome] <= cutoff:
            row["outcome"] = outcome
            if outcome == "swapped":
                row["wait_s"] = row["swapped"] - planned
        elif row.get("admission_s", math.inf) <= cutoff:
            row["outcome"] = "accepted_pending"
        elif row.get("rpc", math.inf) <= cutoff:
            row["outcome"] = "admission_unknown"
        else:
            row["outcome"] = "not_submitted"
        if row["measurement_arrival"]:
            cohort.append(row)
    for bid, items in evidence_by_batch.items():
        if bid not in batches:
            errors.append(f"native evidence references unknown batch {bid}")
            continue
        b = batches[bid]
        for e in items:
            if "members" in e and e["members"] != b["members"]:
                errors.append(f"batch {bid} commitment members differ from bid")
            if "tx_hashes" in e and e["tx_hashes"] != b["tx_hashes"]:
                errors.append(f"batch {bid} commitment hashes differ from bid")
            providers = sorted(set(str(p).lower().removeprefix("0x") for p in e.get("providers", [])))
            if "signed_votes" in e:
                signers = {p.lower().removeprefix("0x") for p in e["signed_votes"]}
                if signers != set(providers) or any(not v.get("digest") or not v.get("signature")
                                                     for v in e["signed_votes"].values()):
                    errors.append(f"batch {bid} signer records disagree with provider evidence")
            if providers and b["providers"] and providers != b["providers"]:
                errors.append(f"batch {bid} has conflicting evidence")
            elif providers:
                b["providers"] = providers
    for b in batches.values():
        if mode == "shutter" and any("swapped" in orders.get(oid, {}) and orders[oid].get("batch_id") == b["batch_id"]
                                     for oid in b["members"]):
            if len([p for p in b["providers"] if p]) != 3:
                errors.append(f"native batch {b['batch_id']} with swaps lacks three distinct providers")
        if b["size"] and start <= b["t"] < stop:
            measured_batches.append(b)
    totals = Counter(r["outcome"] for r in cohort)
    swapped = totals["swapped"]
    waits = sorted(r["wait_s"] for r in cohort if "wait_s" in r)
    dispatch_lags = [r["dispatch_lag_s"] for r in cohort if r.get("dispatch", math.inf) <= cutoff]
    pending = sum(totals[k] for k in ("not_submitted", "admission_unknown", "accepted_pending"))
    rows = [orders[k] for k in sorted(orders)]
    # Right-open measurement window applies to observed throughput events, independent of arrival cohort.
    def window_events(kind):
        return sum(start <= r.get(kind, math.inf) < stop for r in rows)
    m.update(planned=len(cohort), dispatched=sum(r.get("dispatch", math.inf) <= cutoff for r in cohort),
             submitted=sum(r.get("rpc", math.inf) <= cutoff for r in cohort),
             acknowledged=sum(r.get("ack", math.inf) <= cutoff for r in cohort),
             admitted=sum(r.get("admission_s", math.inf) <= cutoff for r in cohort),
             refused=totals["rejected"], skipped=totals["skipped"], reverted=totals["reverted"], terminated=totals["terminated"],
             unknown=totals["admission_unknown"], unsubmitted=totals["not_submitted"],
             accepted_pending=totals["accepted_pending"], pending=pending, cohort_swaps=swapped,
             non_swaps=len(cohort)-swapped, completion_fraction=swapped/len(cohort) if cohort else None,
             mean_dispatch_lag_s=mean(dispatch_lags), max_dispatch_lag_s=max(dispatch_lags, default=None),
             window_acks=window_events("ack"), window_batched_orders=window_events("batch"),
             window_decrypted_orders=window_events("decrypted"),
             window_swaps=window_events("swapped"), throughput=window_events("swapped")/duration,
             drain_swaps=sum(stop <= r.get("swapped", math.inf) <= cutoff for r in rows),
             rejection_fraction=totals["rejected"]/len(cohort) if cohort else None,
             mean_wait_s=mean(waits), p50_wait_s=quantile(waits, .50), p95_wait_s=quantile(waits, .95),
             measured_batches=len(measured_batches), mean_batch_size=mean([b["size"] for b in measured_batches]),
             full_batch_fraction=mean([int(b["size"] == batch_size) for b in measured_batches]))
    pilot = cfg.get("pilot", batch_size == 8 and rate == 0.30 and start == 60 and duration == 180)
    if pilot and (m["planned"] != 54 or not m["window_swaps"] or not m["measured_batches"] or m["unsubmitted"]):
        errors.append("pilot did not verify arrival, submission, batch and execution observations")
    cols = ["order_id","planned_s","measurement_arrival","dispatch","dispatch_lag_s","rpc","rpc_lag_s","uncertain","uncertain_reason",
            "ack","accepted","accepted_evidence","admission_s","rejected","rejected_reason","batch_ids","batch_id","batch",
            "decrypted","swapped","skipped",
            "skipped_reason","reverted","reverted_reason","terminated","terminated_reason","tx_hash","outcome","wait_s"]
    csv_output(root/"orders.csv", [{**r, "batch_ids": json.dumps(r.get("batch_ids", []))} for r in rows], cols)
    csv_output(root/"batches.csv", [{**b, "members":json.dumps(b["members"]), "providers":json.dumps(b["providers"])}
                                    for b in batches.values()], ["batch_id","t","size","members","providers"])
    # Transitions before or at each timestamp; compute protocol evidence without assuming ACK order.
    qtimes = [t for t, _ in queue]
    times = sorted(set(range(max(0, math.floor(cutoff))+1)) | {cutoff} | {t for t in (start,stop) if t <= cutoff})
    backlog = []
    for t in times:
        stages = Counter()
        for r in rows:
            if r["planned_s"] > t or any(r.get(k, math.inf) <= t for k in ("rejected",) + TERMINALS):
                continue
            if r.get("admission_s", math.inf) <= t:
                stages["accepted_pending"] += 1
            elif r.get("rpc", math.inf) <= t:
                stages["admission_unknown"] += 1
            else:
                stages["driver_pending"] += 1
        qidx = bisect.bisect_right(qtimes, t)-1
        entry = dict(t=t, **{k:stages[k] for k in ("driver_pending","admission_unknown","accepted_pending")},
                     total=sum(stages.values()), queue=queue[qidx][1] if qidx >= 0 else None,
                     queue_sample_s=qtimes[qidx] if qidx >= 0 else None)
        backlog.append(entry)
        for key, boundary in (("start", start), ("stop", stop), ("end", cutoff)):
            if t == boundary:
                m["backlog_" + key] = entry["total"]
                for stage in ("driver_pending", "admission_unknown", "accepted_pending", "queue"):
                    m[f"{stage}_{key}"] = entry[stage]
    if cutoff < deadline and backlog and backlog[-1]["total"] and m["run_status"] == "complete":
        errors.append("observation ended early with unfinished orders")
    csv_output(root/"backlog.csv", backlog, ["t","driver_pending","admission_unknown","accepted_pending",
                                             "total","queue","queue_sample_s"])
    if cfg.get("receipt_audit") or cfg.get("swap") and not (root / "failure.txt").exists():
        report = audit_receipts(root)
        (root/"receipt-audit.json").write_text(json.dumps(report,indent=2)+"\n")
        m["chain_verified_swaps"] = report["verified_swaps"]


COLORS = {"direct":"#007264", "registered":"#9d471a", "shutter":"#345fac"}


def svg_text(x, y, value, size=13, anchor="start", color="#182126"):
    return (f'<text x="{x:.2f}" y="{y:.2f}" font-family="sans-serif" font-size="{size}" '
            f'text-anchor="{anchor}" fill="{color}">{escape(str(value))}</text>')


def line(x1, y1, x2, y2, color="#bdc5ca", width=1):
    return (f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
            f'stroke="{color}" stroke-width="{width}"/>')


def save_svg(dest, parts, width, height):
    dest.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">'
                    f'<rect width="100%" height="100%" fill="white"/>\n' + "\n".join(parts) + '</svg>\n')


def curve_plot(out, summary, rates, measure, title):
    batches = sorted({r["batch"] for r in summary})
    values = [r[measure+"_max"] for r in summary if r["rate"] in rates and r[measure+"_max"] is not None]
    maximum = max(values, default=1) or 1
    width = max(690, 375*len(rates))
    parts = [svg_text(20, 29, title, 21)]
    for i, mode in enumerate(MODES):
        x = 24+i*149
        parts.extend([line(x,53,x+22,53,COLORS[mode],3), svg_text(x+28,57,mode)])
    for i, rate in enumerate(rates):
        left = 57+i*375
        x = lambda b: left + 28 + 235*batches.index(b)/max(1,len(batches)-1)
        y = lambda v: 290 - 169*v/maximum
        parts.append(svg_text(left+140,90,f"Arrival rate {rate:g} orders/s",15,"middle"))
        for n in range(5):
            v = maximum*n/4
            parts.extend([line(left,y(v),left+289,y(v),"#dae1e3"),
                          svg_text(left-4,y(v)+4,f"{v:.2f}",11,"end")])
        for b in batches:
            parts.append(svg_text(x(b),310,b,12,"middle"))
        parts.append(svg_text(left+140,331,"Configured batch cap",12,"middle"))
        for j, mode in enumerate(MODES):
            group = sorted((r for r in summary if r["rate"] == rate and r["mode"] == mode),
                           key=lambda r:r["batch"])
            prev = None
            for r in group:
                v = r[measure]
                if v is None:
                    prev = None
                    continue
                xx, yy, col = x(r["batch"])+3*(j-1), y(v), COLORS[mode]
                if prev:
                    parts.append(line(*prev,xx,yy,col,2))
                parts.append(line(xx,y(r[measure+"_min"]),xx,y(r[measure+"_max"]),col,2))
                label = f'{mode}, cap {r["batch"]}, mean {v:.4g}'
                parts.append(f'<circle cx="{xx:.2f}" cy="{yy:.2f}" r="4" fill="{col}"><title>'
                             f'{escape(label)}</title></circle>')
                prev = xx,yy
            if measure in ("mean_wait_s", "mean_batch_size"):
                if measure == "mean_wait_s":
                    detail = [f'{r["cohort_swaps"]}/{r["planned"]}' for r in group]
                else:
                    detail = [f'{r["full_batch_fraction"]:.0%}' if r["full_batch_fraction"] is not None
                              else "—" for r in group]
                parts.append(svg_text(left-30,359+j*19,f'{mode}: '+ '  |  '.join(detail),12,color=COLORS[mode]))
    detail = {"mean_wait_s":"Labels show cohort swaps/arrivals in batch-cap order.",
              "mean_batch_size":"Labels show full-batch fractions in batch-cap order."}.get(measure,"")
    parts.append(svg_text(20,429,"Points are run means; bars span observed runs. "+detail,12))
    save_svg(out/(measure+".svg"),parts,width,447)


def backlog_plot(out, valid, rates):
    # All repeats are shown. Dashes mark the measurement boundaries.
    caps = sorted({m["batch"] for m, _ in valid})
    palette = ["#067766","#d06a23","#3d5abb","#783476","#516065"]
    width, height = 420*len(rates)+42, 215*len(MODES)+94
    parts = [svg_text(20,30,"Outstanding orders over time",21)]
    for i, cap in enumerate(caps):
        col = palette[i % len(palette)]
        parts.extend([line(28+i*115,55,52+i*115,55,col,2), svg_text(58+i*115,60,f"Cap {cap}")])
    for col_ix, rate in enumerate(rates):
        for row_ix, mode in enumerate(MODES):
            left, top = 58+col_ix*420, 95+row_ix*215
            traces = []
            for m, root in valid:
                if (m["mode"],m["rate"]) == (mode,rate):
                    with (root/"backlog.csv").open() as stream:
                        traces.append((m,[(float(r["t"]),int(r["total"])) for r in csv.DictReader(stream)]))
            parts.append(svg_text(left,top,f"{mode} · {rate:g} orders/s",14))
            if not traces:
                continue
            ymax = max(1, max(n for _, series in traces for _, n in series))
            xmax = max(1, max(t for _, series in traces for t, _ in series))
            x = lambda t:left+t*338/xmax
            y = lambda n:top+153-126*n/ymax
            for n in {0,round(ymax/2),ymax}:
                parts.extend([line(left,y(n),left+338,y(n),"#dae1e3"),svg_text(left-5,y(n)+4,n,11,"end")])
            cfg = traces[0][0]
            for t in (cfg["warmup_s"],cfg["warmup_s"]+cfg["measurement_s"]):
                parts.append(f'<path d="M{x(t):.2f} {top+20} V {top+153}" stroke="#999" stroke-dasharray="3 4"/>')
            for m, series in traces:
                points = " ".join(f"{x(t):.1f},{y(n):.1f}" for t,n in series)
                color = palette[caps.index(m["batch"]) % len(palette)]
                parts.append(f'<polyline points="{points}" stroke="{color}" stroke-width="1.6" fill="none">'
                             f'<title>{escape(m["run"])}</title></polyline>')
            parts.append(svg_text(left,top+172,0,11))
            parts.append(svg_text(left+338,top+172,f"{xmax:g} s",11,"end"))
    save_svg(out/"backlog.svg",parts,width,height)


def aggregate(root, out):
    root, out = Path(root), Path(out)
    found = []
    for config in sorted(root.rglob("config.json")):
        # Skip environment configs created by devnet setup.
        try:
            cfg = json.loads(config.read_text())
        except ValueError:
            cfg = {}
        if not isinstance(cfg,dict) or not {"mode","rate","batch"} <= cfg.keys():
            continue
        m = analyze_run(config.parent)
        m["run"] = str(config.parent.relative_to(root))
        found.append((m,config.parent))
    out.mkdir(parents=True,exist_ok=True)
    runs = [m for m, _ in found]
    run_columns = list(dict.fromkeys(k for m in runs for k in m if k != "errors")) + ["errors"]
    csv_output(out/"runs.csv",[{**m, "errors":" | ".join(m["errors"])} for m in runs],run_columns)
    valid = [(m, d) for m,d in found if m["valid"]]
    groups = defaultdict(list)
    paired_traces = {}
    for m, _ in valid:
        key = (m["rate"], m["repeat"], m["warmup_s"], m["measurement_s"])
        if paired_traces.setdefault(key, m["trace_sha256"]) != m["trace_sha256"]:
            raise ValueError(f"different arrival schedules in paired runs for rate {key[0]}, repeat {key[1]}")
        groups[m["mode"],m["rate"],m["batch"]].append(m)
    summary = []
    for (mode,rate,batch), ms in sorted(groups.items()):
        repeats = [m["repeat"] for m in ms if m["repeat"] is not None]
        if len(repeats) != len(set(repeats)):
            raise ValueError(f"multiple successful runs for the same repeat of {mode}, {rate}, {batch}")
        r = dict(mode=mode,rate=rate,batch=batch,repeats=len(ms),
                 planned=sum(m["planned"] for m in ms),cohort_swaps=sum(m["cohort_swaps"] for m in ms),
                 refused=sum(m["refused"] for m in ms), terminated=sum(m["terminated"] for m in ms),
                 pending=sum(m["pending"] for m in ms))
        for k in ("dispatched","submitted","acknowledged","admitted","skipped","reverted","unknown",
                  "unsubmitted","accepted_pending","measured_batches","window_swaps","drain_swaps"):
            r[k] = sum(m[k] for m in ms)
        r["completion_fraction"] = r["cohort_swaps"]/r["planned"] if r["planned"] else None
        for k in MEASURES:
            values = [m[k] for m in ms if m[k] is not None]
            r.update({k:mean(values), k+"_min":min(values,default=None), k+"_max":max(values,default=None),
                      k+"_observed_runs":len(values)})
        summary.append(r)
    cols = list(summary[0]) if summary else ["mode","rate","batch","repeats","planned","cohort_swaps"]
    csv_output(out/"summary.csv",summary,cols)
    csv_output(out/"proportional.csv",[r for r in summary if math.isclose(r["rate"]*10,r["batch"])],cols)
    if valid:
        rates = sorted({r["rate"] for r in summary if not (r["batch"] == 4 and r["rate"] == .4)})
        if not rates:
            rates = sorted({r["rate"] for r in summary})
        for k, title in (("throughput","Observed swap throughput (orders/s)"),("mean_wait_s","Arrival-to-swap wait (s)"),
                         ("mean_batch_size","Observed orders per nonempty batch")):
            curve_plot(out,summary,rates,k,title)
        backlog_plot(out,valid,rates)
    expected = {(m["mode"],m["rate"],m["batch"]) for m in runs if "mode" in m}
    if (root/"matrix.json").exists():
        expected = {(mode,float(rate),int(batch)) for mode,batch,rate in json.loads((root/"matrix.json").read_text())["cases"]}
    missing = sorted(expected - set(groups))
    status = {"runs":len(found), "valid_runs":len(valid), "failed_attempts":len(found)-len(valid),
              "groups":len(groups), "expected_groups":len(expected),
              "missing":[dict(mode=m,rate=r,batch=b) for m,r,b in missing],
              "complete":bool(expected) and set(groups) == expected}
    (out/"matrix-status.json").write_text(json.dumps(status,indent=2)+"\n")
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", nargs="?",type=Path)
    parser.add_argument("--aggregate",metavar="ROOT",type=Path)
    parser.add_argument("--out",type=Path,help="aggregate output directory (default ROOT/analysis)")
    args = parser.parse_args()
    if args.aggregate is not None and args.run_dir is None:
        result = aggregate(args.aggregate, args.out or args.aggregate/"analysis")
        print(json.dumps(result,indent=2))
        return 0 if result["complete"] else 1
    if args.run_dir is None or args.out or args.aggregate:
        parser.error("supply one run directory or --aggregate ROOT [--out DIR]")
    result = analyze_run(args.run_dir)
    print(json.dumps(result,indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
