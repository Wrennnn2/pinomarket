"""Capture and independently replay Market.sol events and virtual balances on the local chain."""
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


# Ethereum Keccak-256 of the ABI signatures in evm/src/Market.sol.
SWAPPED = "0xf067e8ca829f67e4f9be38e977ceedd503b4602e190ac8c71415bc72d2b8663a"
SKIPPED = "0x2efb45d1f1180fe318f88449fab61de63dde30f48881bd4b9052158c6358805e"
BATCH = "0xd5acd4c41698e6a8df10253c094b270db40a0b7925122635c5632cde2f387bdc"
INITIAL = 1_000_000


def read(path):
    return json.loads(path.read_text())


def check(predicate, message):
    if not predicate:
        raise ValueError(message)


def canonical(value, length):
    body = value.lower().removeprefix("0x")
    check(len(body) == 2*length and re.fullmatch("[a-f0-9]+", body), f"invalid {length}-byte hex")
    return "0x"+body


def evidence(root, mode):
    directory = root / ("native" if mode == "shutter" else "pinomarket")
    deployment = read(directory / "deployment.json")
    check(int(deployment["status"], 16) == 1, "market deployment reverted")
    market = canonical(deployment["contractAddress"], 20)
    if mode == "shutter":
        orders = {int(r["order_id"]): (canonical(r["trader"],20),canonical(r["tx_hash"],32))
                  for r in read(directory / "orders.json")}
    else:
        traders = read(directory/"evm-config.json")["traders"]
        orders = {int(k[7:]): (canonical(v,20),None) for k,v in traders.items() if k.startswith("trader-")}
    check(len(set(a for a,_ in orders.values())) == len(orders), "duplicate trader address")
    return directory, deployment, market, orders


def capture_chain_state(ctx):
    directory, deployment, market, orders = evidence(ctx.run_dir, ctx.mode)
    receipts = [read(p) for p in sorted((directory/"receipts").glob("*.json"))]
    # Pin both eth_getLogs and eth_call to the block of the latest saved receipt.
    # Measurements end before this archival read, and use only timed client observations.
    height = max([int(deployment["blockNumber"],16)] + [int(r["blockNumber"],16) for r in receipts])
    block = hex(height)
    block_hash = ctx.call("eth_getBlockByNumber", [block,False])["hash"]
    logs = ctx.call("eth_getLogs",[{"address":market,"fromBlock":deployment["blockNumber"],"toBlock":block}])

    def getter(selector, address=""):
        data = "0x"+selector+(address[2:].rjust(64,"0") if address else "")
        return int(ctx.call("eth_call",[{"to":market,"data":data},block]),16)

    def balances(entry):
        addr, _ = entry
        return addr, [getter("235b625d",addr), getter("cd88e558",addr)]

    with ThreadPoolExecutor(max_workers=8) as pool:
        balances_at_block = dict(pool.map(balances, orders.values()))
    known = {r["transactionHash"].lower() for r in receipts}
    extra_hashes = sorted({l["transactionHash"].lower() for l in logs} - known)
    snapshot = dict(market=market, block=height, block_hash=block_hash, logs=logs,
                    extra_receipts=[ctx.call("eth_getTransactionReceipt",[h]) for h in extra_hashes],
                    reserve_quote=getter("93778609"), reserve_asset=getter("f85cb5c8"),
                    balances=balances_at_block)
    (directory/"chain-snapshot.json").write_text(json.dumps(snapshot, separators=(",",":"))+"\n")


def log_key(log):
    return (int(log["blockNumber"],16), int(log["logIndex"],16))


def log_identity(log):
    return (canonical(log["address"],20), canonical(log["blockHash"],32),
            canonical(log["transactionHash"],32), int(log["transactionIndex"],16),
            tuple(canonical(topic,32) for topic in log["topics"]), log["data"].lower(),
            bool(log.get("removed", False)))


def audit_native_votes(directory, events, batches, executed):
    """Match timed commitment evidence to the keyper's signer-verified vote records."""
    ready = read(directory/"ready.json")
    allowed = {canonical(p,20) for p in ready["pinned_contracts"]["providers"].values()}
    check(len(allowed) == 3, "readiness evidence lacks three different providers")
    votes = defaultdict(dict)
    for line in (directory/"protocol-trace.jsonl").read_text().splitlines():
        record = json.loads(line)
        fields = record["fields"]
        if fields[1] != "vote":
            continue
        _, _, _, block, scope, provider, digest, signature, raw_hashes = fields
        hashes = tuple(canonical(h,32) for h in raw_hashes.split(","))
        key = (record["source"],int(block),scope,hashes)
        votes[key][canonical(provider,20)] = (canonical(digest,32),canonical(signature,65))
    verified = set()
    for e in events:
        if e["kind"] != "batch_evidence":
            continue
        bid = str(e["batch_id"])
        b = batches[bid]
        ordered = tuple(canonical(h,32) for h in b["tx_hashes"])
        key = (e["keyper"],int(b["target_block"]),e["bid_scope"],ordered)
        actual = {canonical(p,20):(canonical(v["digest"],32),canonical(v["signature"],65))
                  for p,v in e["signed_votes"].items()}
        check(allowed == set(actual) and actual == votes.get(key), "native vote evidence differs from keyper trace")
        verified.add(bid)
    check(executed <= verified, "executed native bid lacks signer-verified keyper trace")
    return len(verified)


def audit_receipts(run_dir):
    root = Path(run_dir)
    cfg = read(root/"config.json")
    mode = cfg["mode"]
    directory, deployment, market, orders = evidence(root,mode)
    count = int(cfg["count"])
    check(set(orders) == set(range(count)), "wallet manifest does not cover every order")
    events = [json.loads(line) for line in (root/"events.jsonl").read_text().splitlines()]
    batches = {str(e["batch_id"]): e for e in events if e["kind"] == "batch"}
    terminals = {int(e["order_id"]): e for e in events if e["kind"] in ("swapped","skipped","reverted")}
    snapshot = read(directory/"chain-snapshot.json")
    check(snapshot["market"] == market and snapshot["block"] >= int(deployment["blockNumber"],16),
          "invalid snapshot address or height")
    snapshot_logs = {log_key(l): log_identity(l) for l in snapshot["logs"]}
    check(len(snapshot_logs) == len(snapshot["logs"]), "duplicate log index in eth_getLogs")
    memberships = defaultdict(set)
    for bid, b in batches.items():
        for i in b["members"]:
            memberships[int(i)].add(bid)
    by_trader = {a:i for i,(a,_) in orders.items()}
    local_receipts = [read(p) for p in (directory/"receipts").glob("*.json")]
    receipts = local_receipts + snapshot["extra_receipts"]
    receipts.sort(key=lambda r: (int(r["blockNumber"],16),int(r["transactionIndex"],16)))
    outcomes, receipt_logs, hashes, positions, block_hashes = {}, {}, set(), set(), {}
    reserve_q = reserve_a = INITIAL
    balances = {a: [INITIAL,0] for a in by_trader}
    for r in receipts:
        tx = canonical(r["transactionHash"],32)
        height = int(r["blockNumber"],16)
        position = (height,int(r["transactionIndex"],16))
        block_hash = canonical(r["blockHash"],32)
        check(int(deployment["blockNumber"],16) <= height <= snapshot["block"], "receipt outside snapshot")
        check(block_hashes.setdefault(height,block_hash) == block_hash, "different block hashes at one height")
        if height == snapshot["block"]:
            check(block_hash == canonical(snapshot["block_hash"],32), "receipt is not in snapshot block")
        check(tx not in hashes and position not in positions, "duplicate receipt hash or index")
        hashes.add(tx)
        positions.add(position)
        check(canonical(r["to"],20) == market, "wrong receipt recipient")
        status = int(r["status"],16)
        check(status in (0,1), "invalid EVM receipt status")
        if not status:
            check(not r["logs"], "reverted receipt has logs")
            if mode == "shutter":
                ids = [i for i,(addr,h) in orders.items() if h == tx and addr == canonical(r["from"],20)]
            else:
                ids = [i for i,e in terminals.items() if e["tx_hash"].lower() == tx]
                check(ids and set(ids) == set(batches[str(terminals[ids[0]]["batch_id"])]["members"]),
                      "reverted transaction does not account for its entire batch")
            check(ids, "reverted receipt lacks order mapping")
            for i in ids:
                check(i not in outcomes, f"two executions for order {i}")
                outcomes[i] = ("reverted",tx)
            continue
        receipt_members, marker = [], None
        for log in sorted(r["logs"],key=log_key):
            key = log_key(log)
            check(not log.get("removed",False) and key[0] == height
                  and canonical(log["transactionHash"],32) == tx and canonical(log["blockHash"],32) == block_hash
                  and int(log["transactionIndex"],16) == position[1], "receipt log identity mismatch")
            check(key not in receipt_logs, "duplicate block log index")
            check(canonical(log["address"],20) == market and marker is None, "wrong emitter or log after batch marker")
            receipt_logs[key] = log_identity(log)
            topics = [canonical(t,32) for t in log["topics"]]
            check(topics, "anonymous market log")
            if topics[0] == BATCH:
                check(mode != "shutter" and len(topics) == 3 and log["data"] == "0x", "invalid BatchExecuted")
                marker = str(int(topics[1],16))
                check(marker in batches and canonical(batches[marker]["lock_id"],32) == topics[2]
                      and batches[marker]["members"] == receipt_members, "batch evidence differs from BatchExecuted")
                continue
            check(topics[0] in (SWAPPED,SKIPPED) and len(topics) >= 2 and int(topics[1],16) < 2**160,
                  "invalid market order topic")
            trader = canonical(topics[1][-40:],20)
            check(trader in by_trader, "unenrolled receipt trader")
            oid = by_trader[trader]
            check(oid not in outcomes, f"two executions for order {oid}")
            receipt_members.append(oid)
            if mode == "shutter":
                check(orders[oid][1] == tx and canonical(r["from"],20) == trader, "wrong native signed order")
                for bid in memberships[oid]:
                    b = batches[bid]
                    j = b["members"].index(oid)
                    check(canonical(b["tx_hashes"][j],32) == tx, "native bid and execution hashes differ")
            data = log["data"].removeprefix("0x")
            if topics[0] == SWAPPED:
                check(len(topics) == 2 and len(data) == 192, "malformed Swapped log")
                buy, amount_in, amount_out = [int(data[i:i+64],16) for i in (0,64,128)]
                quoted = reserve_a * amount_in // (reserve_q + amount_in)
                check(buy == 1 and cfg["swap"]["buy"] and amount_in == cfg["swap"]["amount_in"]
                      and amount_out >= cfg["swap"]["min_out"] and amount_out == quoted,
                      f"order {oid} swap direction, amount or constant-product output mismatch")
                reserve_q += amount_in
                reserve_a -= amount_out
                balances[trader][0] -= amount_in
                balances[trader][1] += amount_out
                outcomes[oid] = ("swapped",tx)
            else:
                check(mode != "shutter" and len(topics) == 3 and int(topics[2],16) == 0
                      and len(data) == 64 and 1 <= int(data,16) <= 5, "malformed OrderSkipped log")
                outcomes[oid] = ("skipped",tx)
        if mode == "shutter":
            check(len(receipt_members) == 1, "native success does not contain exactly one order")
        else:
            check(marker is not None, "successful batch lacks final BatchExecuted event")
    check(receipt_logs == snapshot_logs, "eth_getLogs disagrees with receipt log set")
    check((reserve_q,reserve_a) == (snapshot["reserve_quote"], snapshot["reserve_asset"]), "AMM reserve mismatch")
    check(balances == snapshot["balances"], "trader quote/asset balances disagree with receipt replay")
    for i,e in terminals.items():
        check(outcomes.get(i) == (e["kind"],canonical(e["tx_hash"],32)), f"terminal event disagrees with EVM for {i}")
        check(str(e["batch_id"]) in memberships[i], f"terminal event references wrong batch for {i}")
    verified_bids = None
    if mode == "shutter" and cfg.get("receipt_audit"):
        executed = {str(e["batch_id"]) for e in terminals.values()}
        verified_bids = audit_native_votes(directory, events, batches, executed)
    return dict(block=snapshot["block"], verified_receipts=len(receipts), verified_traders=len(balances),
                verified_native_bids=verified_bids,
                verified_logs=len(receipt_logs), verified_swaps=sum(k=="swapped" for k,h in outcomes.values()),
                timed_execution_orders=len(terminals), chain_only_orders=sorted(set(outcomes)-set(terminals)),
                reserve_quote=reserve_q, reserve_asset=reserve_a)
