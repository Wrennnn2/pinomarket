"""Offline timing audit. Run from repository root with python3 -B. No RPC or protocol execution.

Times are UTC Unix seconds. Block Number lines are Anvil's publication logs, not the
miner's candidate snapshot. The raw RPC log has no hash. Per-bid serial sends and
serial successful provider GETs are joined by ordinal to hashed driver events;
receipt block hashes, method counts, clock consistency and source line numbers are checked.
A provider GET completion is an observation upper bound on plaintext availability.
The first full key-publication log is immediately before libp2p Publish, not key delivery.
"""

import csv
import json
import re
import statistics
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

RESULTS = Path("runs/open-loop/matrix")
OUT = Path(__file__).resolve().parent
ANVIL = Path("runs/primev-native-env/anvil-31337.log")
RAW_LOGS = Path("runs/primev-native/run-logs")
KEY_CLOCK = re.compile(r"(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\.\d{6})")
KEY_MESSAGE = re.compile(r"DecryptionKeys\{firstIdentity=0x([a-f0-9]+), numKeys=(\d+)")
GET = re.compile(r"time=(\S+) .*?http_status=(\d+) .*? duration=([\d.]+)(ns|µs|ms|s)")
SCALE = {"ns": 1e-9, "µs": 1e-6, "ms": 1e-3, "s": 1}
IDENTITY = re.compile(r"identity=([a-f0-9]+) tx_hash=(0x[a-f0-9]+)")


def read_json(path):
    return json.loads(path.read_text())


def unix(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def read_anvil():
    sends = []
    mined = {}
    blocks = defaultdict(list)
    last_block = None
    for line_no, line in enumerate(ANVIL.open(), 1):
        if line.rstrip().endswith("eth_sendRawTransaction"):
            sends.append((unix(line.split()[0]), line_no))
        elif "Transaction: 0x" in line:
            mined[line.split()[-1]] = line_no
        elif "Block Number: " in line:
            last_block = (int(line.split()[-1]), unix(line.split()[0]), line_no)
        elif "Block Hash: " in line and last_block:
            height, ts, number_line = last_block
            blocks[height].append((ts, number_line, line.split()[-1]))
            last_block = None
    sends.sort()
    return sends, mined, blocks


def key_publications(log_dir):
    pubs = defaultdict(list)
    for keyper in sorted(log_dir.glob("keyper-*.log")):
        votes = {}
        offsets = []
        messages = []
        for i, line in enumerate(keyper.open(), 1):
            if line.startswith("OPEN_LOOP vote "):
                fields = line.split()
                votes[fields[6].removeprefix("0x")] = int(fields[2]) / 1e9
                continue
            clock = KEY_CLOCK.search(line)
            if not clock:
                continue
            display = datetime.strptime(clock[1], "%Y/%m/%d %H:%M:%S.%f").replace(tzinfo=timezone.utc).timestamp()
            received = re.search(r"received message .*?Commitment\{commitment_digest=(?:0x)?([0-9a-f]+)", line)
            if received and received[1] in votes:
                offsets.append(display - votes[received[1]])
            key = KEY_MESSAGE.search(line)
            if key and "sending message" in line:
                messages.append(((key[1], int(key[2])), display, i))
        # The keyper's timezone-less console applies an extra zone conversion. Derive
        # its whole-hour offset separately from source UnixNano events for each file.
        assert len(offsets) >= 20
        offset = 3600 * round(statistics.median(offsets) / 3600)
        assert abs(statistics.median(offsets) - offset) < .005
        for identity, display, line_no in messages:
            pubs[identity].append((display - offset, keyper.name, line_no))
    return pubs


def read_provider(log_dir):
    identities = {}
    failed_hashes = []
    for i, line in enumerate((log_dir / "sequencer.log").open(), 1):
        if "Successfully encrypted transaction" in line:
            m = IDENTITY.search(line)
            identities[m[2]] = m[1]
        elif "Transaction is not decrypted tx_hash=" in line:
            failed_hashes.append(("0x" + line.split("tx_hash=")[-1].strip(), i))
    successes = []
    failures = defaultdict(list)
    failed_count = 0
    for i, line in enumerate((log_dir / "provider-1.log").open(), 1):
        if "path=/v1/provider/get_decrypted_transaction " not in line:
            continue
        m = GET.search(line)
        ts, status, duration = unix(m[1]), int(m[2]), float(m[3]) * SCALE[m[4]]
        if status == 0:
            successes.append((ts, i))
        else:
            assert status == 500
            tx, source_line = failed_hashes[failed_count]
            failures[tx].append((ts, duration, i, source_line))
            failed_count += 1
    assert failed_count == len(failed_hashes)
    return identities, successes, failures


def window(items, start):
    # Bids are 10 s apart. Every observed relay group fits in the following 6 s.
    return items[bisect_left(items, (start, 0)):bisect_left(items, (start + 6, 0))]


def delta(ts, cutoff):
    return round(1000 * (ts - cutoff), 3)


def audit_run(run, anvil_sends, mined, blocks):
    ready = read_json(run / "native/ready.json")
    log_dir = RAW_LOGS / ready["private_log_directory_name"]
    anchor = ready["setup_complete_wall_ns"] / 1e9
    identities, provider_gets, failures = read_provider(log_dir)
    key_messages = key_publications(log_dir)
    checks = read_json(run / "native/inclusion-checks.json")
    events = defaultdict(list)
    for line in (run / "events.jsonl").open():
        event = json.loads(line)
        if event.get("batch_id"):
            events[event["batch_id"]].append(event)
    bids, orders = [], []
    for batch_id, check in checks.items():
        group = events[batch_id]
        bid = next(e for e in group if e["kind"] == "batch")
        vote = next(e for e in group if e["kind"] == "batch_evidence")
        decrypted = [e for e in group if e["kind"] == "decrypted"]
        bid_ts = bid["source_wall_ns"] / 1e9
        vote_ts = vote["source_wall_ns"] / 1e9
        height = check["target_block"]
        cutoff, block_line, target_hash = min(blocks[height], key=lambda b: abs(b[0] - bid_ts))
        hashes = bid["tx_hashes"]
        key_set = min(identities[h] for h in hashes), len(hashes)
        pubs = key_messages[key_set]
        # The archived key protocol sorts identities before publishing the batch.
        assert len({name for _, name, _ in pubs}) == len(pubs) == 3
        key_ts, keyper, key_line = min(pubs)
        assert 0 <= key_ts - bid_ts < 1
        sends = window(anvil_sends, bid_ts)
        gets = window(provider_gets, bid_ts)
        assert len(sends) == len(decrypted) == len(gets) == len(hashes)
        assert {e["tx_hash"] for e in decrypted} == set(hashes)
        late_counts = 0
        common = dict(config=run.parent.name, batch_id=batch_id, target_height=height,
                      phase="measurement" if 60 <= bid["t"] < 240 else ("warmup" if bid["t"] < 60 else "drain"),
                      bid_host_s=bid["t"], bid_unix_s=bid_ts, threshold_vote_source_unix_s=vote_ts,
                      target_block_log_unix_s=cutoff, target_block_log_line=block_line,
                      target_block_hash=target_hash, source_log_dir=log_dir.name,
                      first_key_send_unix_s=key_ts, keyper_file=keyper, first_key_send_line=key_line,
                      first_key_send_minus_block_ms=delta(key_ts, cutoff))
        for pos, (e, (send, rpc_line), (get, get_line)) in enumerate(zip(decrypted, sends, gets), 1):
            h = e["tx_hash"]
            receipt = read_json(run / "native/receipts" / (h + ".json"))
            actual = int(receipt["blockNumber"], 16)
            assert receipt["transactionHash"] == h
            assert abs(send - anchor - e["t"]) < .06
            assert -.001 <= send-get < .1
            assert actual in (height, height + 1)
            which = [b for b in blocks[actual] if b[2] == receipt["blockHash"] and b[1] >= mined[h]]
            assert len(which) == 1 and which[0][1] - mined[h] < 150
            late_counts += int(actual != height)
            bad = failures.get(h, [])
            # Provider completion stamps are truncated to milliseconds. Its access
            # duration gives a conservative lower bound on a failed query's start.
            if bad:
                assert all(bid_ts - .001 <= ts <= get + .001 for ts, *_ in bad)
                ts, duration, fail_line, seq_line = bad[-1]
            orders.append(dict(**common, order_id=e["order_id"], tx_hash=h, submit_ordinal=pos,
                               bid_ordinal=hashes.index(h)+1, observed_decrypt_host_s=e["t"],
                               provider_success_unix_s=get, provider_success_line=get_line,
                               provider_success_minus_block_ms=delta(get, cutoff),
                               last_provider_fail_unix_s=ts if bad else "",
                               last_failed_get_start_lower_minus_block_ms=delta(ts-duration, cutoff) if bad else "",
                               last_provider_fail_line=fail_line if bad else "",
                               last_seq_not_decrypted_line=seq_line if bad else "",
                               rpc_method_unix_s=send, rpc_method_log_line=rpc_line,
                               rpc_method_minus_block_ms=delta(send, cutoff),
                               mined_tx_log_line=mined[h], mined_height=actual, missed=actual!=height))
        bids.append(dict(**common, members=len(hashes), late_orders=late_counts,
                         vote_source_minus_block_ms=delta(vote_ts, cutoff),
                         rpc_first_minus_block_ms=delta(sends[0][0], cutoff),
                         rpc_last_minus_block_ms=delta(sends[-1][0], cutoff)))
    assert len(provider_gets) == len(orders)
    return bids, orders


def main():
    sends, mined, blocks = read_anvil()
    bids, orders = [], []
    for run in sorted(RESULTS.glob("shutter-*/attempt-001")):
        rb, ro = audit_run(run, sends, mined, blocks)
        bids.extend(rb)
        orders.extend(ro)
    assert len(bids) == 247 and len(orders) == 1495
    for name, rows in (("bids", bids), ("orders", orders)):
        with (OUT / f"timing-{name}.csv").open("w", newline="") as stream:
            wr = csv.DictWriter(stream, fieldnames=rows[0].keys())
            wr.writeheader()
            wr.writerows(rows)


if __name__ == "__main__":
    main()
