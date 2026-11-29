#!/usr/bin/env python3
"""Run and audit one Common Registration crash-stop experiment on loopback."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import runpy
import signal
import socket
import time
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs" / "security" / "node-failure"
WINDOW_BLOCKS = 24
BLOCK_INTERVAL = "500ms"
VICTIM = 4
# Submit in reverse identity order so a successful receipt alone cannot pass.
SUBMISSIONS = (("carol", 70_000), ("alice", 100_000))

EXPERIMENT = runpy.run_path(str(ROOT / "scripts" / "anvil-experiment.py"))
Anvil = EXPERIMENT["Anvil"]
array = EXPERIMENT["array"]
batch_calldata = EXPERIMENT["batch_calldata"]
must = EXPERIMENT["must"]
get_json = EXPERIMENT["get_json"]
pool_state = EXPERIMENT["pool_state"]
read_json = EXPERIMENT["read_json"]
reserve_ports = EXPERIMENT["reserve_ports"]
run = EXPERIMENT["run"]
save_json = EXPERIMENT["save_json"]
start_process = EXPERIMENT["start_process"]


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def wait_for(description, check, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {description}")


def states(peers):
    return {peer["id"]: get_json(peer["api"] + "/state") for peer in peers}


def check_open(states_by_node, round_info, spare_blocks=0):
    for node, state in states_by_node.items():
        round_state = state["round"]
        must(round_state is not None and
             all(round_state[key] == round_info[key]
                 for key in ("number", "open_height", "close_height")) and
             not round_state["registered"] and not round_state["lists"] and
             state["height"] + spare_blocks < round_info["close_height"] and
             not state["registrations"] and state["active_service"] is None and
             not state["services"] and not state["queue"] and not state["results"],
             f"{node} is past the required pre-registration barrier at height {state['height']}")


def offline_evidence(process, endpoint_ports):
    must(process.poll() == -signal.SIGKILL, "Target process was not reaped after SIGKILL")
    checks = {}
    for name, port in endpoint_ports.items():
        with socket.socket() as probe:
            probe.settimeout(1)
            checks[name] = probe.connect_ex(("127.0.0.1", port))
        must(checks[name] == errno.ECONNREFUSED, f"Target {name} port {port} still reachable")
    return {"pid": process.pid, "returncode": process.returncode,
            "endpoint_ports": endpoint_ports, "connect_ex": checks, "checked_at": utc_now()}


def deploy_market(chain, artifact, config):
    constructor = run("cast", "abi-encode", "constructor(address[],address[],uint256)",
                      array(config["traders"].values()), array(config["signers"]), config["quorum"])
    bytecode = read_json(artifact)["bytecode"]["object"]
    tx = chain.send(chain.accounts[0], bytecode + constructor[2:], gas=8_000_000)
    chain.mine()
    receipt = chain.rpc("eth_getTransactionReceipt", tx)
    must(receipt and receipt["status"] == "0x1" and receipt["contractAddress"],
         "BatchMarket deployment failed")
    return receipt


def archive_comet(directory, rpc, height):
    def committed():
        response = get_json(f"{rpc}/commit?height={height}")
        return (response.get("result") or {}).get("canonical")

    wait_for(f"canonical CometBFT commit at height {height}", committed)
    archive = directory / "comet"
    archive.mkdir()
    for current in range(1, height + 1):
        for method in ("block", "commit"):
            raw = get_json(f"{rpc}/{method}?height={current}")
            must("result" in raw, f"Cannot archive {method} {current}: {raw}")
            save_json(archive / f"{method}-{current}.json", raw)


def verify_evm(chain, deployment, config, batch, before, directory, event):
    market = deployment["contractAddress"]
    traders = config["traders"]
    nonce_before = {owner: chain.uint(market, "nextNonce(address)", address)
                    for owner, address in traders.items()}
    must(chain.uint(market, "threshold()") == 4 and chain.uint(market, "nextBatch()") == 1
         and chain.uint(market, "executedLock(bytes32)", batch["lock_id"]) == 0
         and all(value == 0 for value in nonce_before.values()), "Unexpected initial contract state")
    must(batch["number"] == 1 and batch["chain_id"] == EXPERIMENT["CHAIN_ID"] and
         batch["contract"].lower() == market.lower(), "Certificate targets the wrong batch or market")

    expected_orders = [
        {"trader": traders[owner].lower(), "buy": True, "amount_in": amount,
         "min_out": 1, "nonce": 0} for owner, amount in sorted(SUBMISSIONS)
    ]
    orders = [{**order, "trader": order["trader"].lower()} for order in batch["orders"]]
    must(expected_orders == orders, "Certificate differs from expected identity order or trade terms")
    calldata = batch_calldata(batch)
    must(calldata.lower() == batch["calldata"].lower(), "Cast and Go disagree on batch calldata")
    tuples = array(f"({o['trader']},true,{o['amount_in']},{o['min_out']},{o['nonce']})"
                   for o in expected_orders)
    digest = chain.uint(market, "batchDigest(uint256,bytes32,(address,bool,uint256,uint256,uint256)[])",
                        batch["number"], batch["lock_id"], tuples)
    must(f"0x{digest:064x}" == batch["digest"].lower(), "On-chain digest disagrees with Go")
    save_json(directory / "evm-pre-settlement.json", {
        "balance_state": before, "next_nonce": nonce_before, "next_batch": 1, "executed_lock": 0,
        "threshold": 4, "contract_digest": f"0x{digest:064x}", "cast_calldata": calldata,
    })

    tx = chain.send(chain.accounts[0], calldata, market, gas=8_000_000)
    event("evm_transaction_submitted", tx_hash=tx)
    chain.mine()
    receipt = chain.rpc("eth_getTransactionReceipt", tx)
    save_json(directory / "settlement-receipt.json", receipt)
    must(receipt and receipt["status"] == "0x1", f"Anvil did not successfully execute {tx}")
    event("evm_receipt_confirmed", tx_hash=tx, block_number=int(receipt["blockNumber"], 16))
    transaction = chain.rpc("eth_getTransactionByHash", tx)
    block = chain.rpc("eth_getBlockByNumber", receipt["blockNumber"], False)
    save_json(directory / "settlement-transaction.json", transaction)
    save_json(directory / "settlement-block.json", block)
    must(receipt["transactionHash"] == tx and receipt["to"].lower() == market.lower() and
         transaction["to"].lower() == market.lower() and
         transaction["input"].lower() == calldata.lower() and
         transaction["blockHash"] == receipt["blockHash"] == block["hash"] and
         block["transactions"] == [tx], "Raw receipt and canonical settlement block disagree")

    swap_topic = run("cast", "keccak", "Swapped(address,bool,uint256,uint256)").lower()
    batch_topic = run("cast", "keccak", "BatchExecuted(uint256,bytes32)").lower()
    logs = receipt["logs"]
    must(all(log["address"].lower() == market.lower() and log["transactionHash"] == tx and
             not log["removed"] for log in logs) and
         [int(log["logIndex"], 16) for log in logs] == [0, 1, 2] and
         [log["topics"][0].lower() for log in logs] == [swap_topic, swap_topic, batch_topic],
         "Expected exactly two Swapped events and one BatchExecuted, with no OrderSkipped")
    batch_log = logs[-1]
    must(len(batch_log["topics"]) == 3 and int(batch_log["topics"][1], 16) == 1 and
         batch_log["topics"][2].lower() == batch["lock_id"].lower() and batch_log["data"] == "0x",
         "BatchExecuted has the wrong number or lock")

    balance = EXPERIMENT["START_BALANCE"]
    expected = {"reserve_quote": balance, "reserve_asset": balance,
                "traders": {owner: {"quote": balance, "asset": 0} for owner in traders}}
    must(expected == before, "Deployment balances differ from the market fixture")
    expected_nonces = nonce_before.copy()
    swaps = []
    for ((owner, amount), log) in zip(sorted(SUBMISSIONS), logs[:-1]):
        output = expected["reserve_asset"] * amount // (expected["reserve_quote"] + amount)
        expected["reserve_quote"] += amount
        expected["reserve_asset"] -= output
        expected["traders"][owner]["quote"] -= amount
        expected["traders"][owner]["asset"] += output
        expected_nonces[owner] += 1
        data = log["data"][2:]
        must(len(data) == 192 and len(log["topics"]) == 2 and
             "0x" + log["topics"][1][-40:].lower() == traders[owner].lower() and
             [int(data[i:i + 64], 16) for i in range(0, 192, 64)] == [1, amount, output],
             f"Swapped event disagrees with the independent pool calculation for {owner}")
        swaps.append({"owner": owner, "trader": traders[owner], "amount_in": amount,
                      "amount_out": output, "log_index": int(log["logIndex"], 16)})

    # Observe a subsequent block and compare all contract logs to the one receipt.
    chain.mine()
    history = chain.rpc("eth_getLogs", {"address": market,
                                        "fromBlock": deployment["blockNumber"], "toBlock": "latest"})
    save_json(directory / "market-logs.json", history)
    after = pool_state(chain, market, traders)
    nonces = {owner: chain.uint(market, "nextNonce(address)", address)
              for owner, address in traders.items()}
    next_batch = chain.uint(market, "nextBatch()")
    executed = chain.uint(market, "executedLock(bytes32)", batch["lock_id"])
    save_json(directory / "evm-verification.json", {
        "expected": expected, "observed": after, "expected_nonces": expected_nonces,
        "observed_nonces": nonces, "swaps": swaps, "transaction_hash": tx,
        "next_batch": next_batch, "executed_lock": executed, "last_checked_at": utc_now(),
        "observed_through_block": int(chain.rpc("eth_blockNumber"), 16),
    })
    must(history == logs and after == expected and nonces == expected_nonces and
         next_batch == 2 and executed == 1, "Omission, duplicate settlement or balance mismatch")
    return tx


def experiment(args, directory, processes, event):
    network = directory / "network"
    with ExitStack() as stack:
        chain = Anvil(stack, directory / "anvil.log")
        base = reserve_ports([i * 10 + j for i in range(5) for j in range(2)] +
                             list(range(100, 105)))
        ports = {"anvil_rpc": urlsplit(chain.url).port,
                 "validator_p2p": [base + i * 10 for i in range(5)],
                 "comet_rpc": [base + i * 10 + 1 for i in range(5)],
                 "app_http": [base + 100 + i for i in range(5)]}
        save_json(directory / "ports.json", {"checked_at": utc_now(), **ports})
        event("anvil_ready_and_validator_ports_checked", **ports)
        run(args.pinocchio, "network", "init", "-dir", network, "-evm", "-nodes", 5,
            "-threshold", 3, "-queue-capacity", 30, "-service-capacity", 2,
            "-base-port", base, "-api-port", base + 100, "-window-blocks", WINDOW_BLOCKS,
            "-block-interval", BLOCK_INTERVAL, "-ordering", "identity")
        manifest = read_json(network / "manifest.json")
        policy = manifest["policy"]
        must((policy["nodes"], policy["faults"], policy["quorum"], policy["threshold"]) == (5, 1, 4, 3)
             and not policy.get("direct_batch") and policy["ordering"] == "identity",
             "Unexpected network parameters")
        peers = manifest["peers"]
        v = peers[VICTIM]
        survivors = peers[:VICTIM]
        config = json.loads(run(args.pinocchio, "network", "evm-config", "-dir", network))
        save_json(directory / "evm-config.json", config)

        for i, peer in enumerate(peers):
            processes[peer["id"]] = start_process(
                stack, directory / f"node{i}.log", args.pinocchio, "network", "node",
                "-config", network / f"node{i}.json")
        run(args.pinocchio, "network", "ready", "-dir", network, "-timeout", "45s")
        startup = {
            peer["id"]: {"pid": processes[peer["id"]].pid,
                         "health": get_json(peer["api"] + "/health"),
                         "comet_status": get_json(peer["rpc"] + "/status")["result"]}
            for peer in peers
        }
        must(len({row["pid"] for row in startup.values()}) == 5 and
             all(process.poll() is None for process in processes.values()) and
             all(row["health"]["ok"] and row["health"]["height"] > 0 for row in startup.values()),
             "Five independent validator processes were not healthy")
        save_json(directory / "five-validator-startup.json", startup)
        event("five_validators_ready", pids={node: row["pid"] for node, row in startup.items()})

        deployment = deploy_market(chain, args.artifact, config)
        save_json(directory / "deployment-receipt.json", deployment)
        market = deployment["contractAddress"]
        event("market_deployed", tx_hash=deployment["transactionHash"], contract=market)
        before = pool_state(chain, market, config["traders"])
        save_json(directory / "market-before.json", before)

        round_info = json.loads(run(args.pinocchio, "network", "open", "-dir", network))
        save_json(directory / "round.json", round_info)
        wait_for("all validators observing the open round",
                 lambda: all((state["round"] or {}).get("number") == round_info["number"]
                             for state in states(peers).values()))
        event("round_open_on_all_five", round=round_info["number"],
              open_height=round_info["open_height"], close_height=round_info["close_height"])

        for i, (owner, quantity) in enumerate(SUBMISSIONS, start=1):
            path = directory / f"submission-{i}.json"
            run(args.pinocchio, "network", "submit", "-dir", network, "-owner", owner,
                "-nonce", 0, "-kind", "buy", "-listing", f"evm:{EXPERIMENT['CHAIN_ID']}:{market}",
                "-quantity", quantity, "-limit", 1, "-out", path, "-timeout", "10s")
            verified = json.loads(run(args.pinocchio, "network", "verify-receipt", "-dir", network,
                                      "-packet", path))
            save_json(directory / f"verified-admission-{i}.json", verified)
            receipt = read_json(path)
            must(verified["verified"] and verified["quorum"] and verified["promises"] >= 4,
                 f"Missing authenticated admission quorum for {owner}")
            event("admission_verified", order=f"{owner}:0", packet_id=receipt["promises"][0]["id"],
                  signers=sorted(promise["node"] for promise in receipt["promises"]))

        pre_exit = states(peers)
        check_open(pre_exit, round_info, spare_blocks=2)
        save_json(directory / "state-pre-exit.json", pre_exit)
        victim = processes[v["id"]]
        must(victim.poll() is None, "Selected victim exited before fault injection")
        fault = {"victim_index": VICTIM, "victim": v["id"], "pid": victim.pid,
                 "signal": "SIGKILL", "signal_sent_at": utc_now(),
                 "pre_exit_height": max(state["height"] for state in pre_exit.values())}
        victim.kill()
        victim.wait(timeout=8)
        fault["exit_confirmed_at"] = utc_now()
        fault["returncode"] = victim.returncode
        save_json(directory / "fault.json", fault)
        event("victim_reaped", **fault)
        victim_ports = {"p2p": ports["validator_p2p"][VICTIM],
                        "comet_rpc": ports["comet_rpc"][VICTIM], "app_http": ports["app_http"][VICTIM]}
        save_json(directory / "victim-offline-after-sigkill.json", offline_evidence(victim, victim_ports))
        post_exit = states(survivors)
        check_open(post_exit, round_info)
        fault["post_exit_height"] = max(state["height"] for state in post_exit.values())
        save_json(directory / "state-post-exit.json", post_exit)
        save_json(directory / "fault.json", fault)
        event("post_exit_pre_registration_barrier", height=fault["post_exit_height"],
              close_height=round_info["close_height"])

        run(args.pinocchio, "network", "wait", "-dir", network, "-processed", 2, "-timeout", "90s")

        def complete():
            current = states(survivors)
            return current if all(len(s["services"]) == 1 and len(s["results"]) == 2 and
                                  not s["queue"] and s["active_service"] is None
                                  for s in current.values()) else None

        final = wait_for("all four validators completing the batch", complete)
        primary = final[survivors[0]["id"]]
        must(all({k: v for k, v in s.items() if k != "height"} ==
                 {k: v for k, v in primary.items() if k != "height"} for s in final.values()),
             "The four remaining validators disagree on business state")
        save_json(directory / "survivor-final-states.json", final)
        save_json(directory / "state-final.json", primary)
        event("four_survivors_completed_opening", registration_height=primary["registrations"][0]["height"],
              lock_height=primary["services"][0]["height"], lock_id=primary["services"][0]["id"],
              snapshot_height=primary["height"])
        batch = json.loads(run(args.pinocchio, "network", "evm-batch", "-dir", network,
                               "-number", 1, "-timeout", "30s"))
        save_json(directory / "batch.json", batch)
        event("evm_batch_certificate_collected", signers=batch["signers"], digest=batch["digest"])
        run(args.pinocchio, "network", "audit", "-dir", network, "-timeout", "60s",
            "-out", directory / "network-audit.json")
        archive_comet(directory, survivors[0]["rpc"], primary["height"] + 1)
        verified = json.loads(run(args.verifier, "-run-dir", directory))
        save_json(directory / "offline-verification.json", verified)
        event("comet_and_certificate_evidence_verified")

        tx = verify_evm(chain, deployment, config, batch, before, directory, event)
        save_json(directory / "victim-offline-after-settlement.json", offline_evidence(victim, victim_ports))
        must(all(processes[peer["id"]].poll() is None for peer in survivors),
             "Another validator exited before settlement verification finished")
        return tx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("pinocchio", "artifact", "verifier", "run-dir"):
        parser.add_argument("--" + option, required=True, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    directory = args.run_dir
    must(RUNS in directory.parents, f"Run directory must be under {RUNS}")
    must(all(path.is_file() and ROOT in path.parents
             for path in (args.pinocchio, args.artifact, args.verifier)),
         "CLI, verifier and contract artifact must exist inside this worktree")
    os.umask(0o077)
    directory.mkdir(parents=True)
    scratch = directory / "tmp"
    scratch.mkdir()
    os.environ["TMPDIR"] = str(scratch)
    started = time.monotonic()
    processes = {}
    status = {"status": "NOT COMPLETED", "started_at": utc_now()}

    def event(name, **details):
        with (directory / "timeline.jsonl").open("a") as trace:
            trace.write(json.dumps({"event": name, "at": utc_now(),
                                    "elapsed_seconds": round(time.monotonic() - started, 6),
                                    **details}, sort_keys=True) + "\n")

    def interrupt(signum, _frame):
        raise InterruptedError(f"Received signal {signum}")

    signal.signal(signal.SIGTERM, interrupt)
    try:
        save_json(directory / "run-config.json", {
            "branch": run("git", "branch", "--show-current"), "commit": run("git", "rev-parse", "HEAD"),
            "anvil": run("anvil", "--version"), "cast": run("cast", "--version"),
            "starting_git_status": run("git", "status", "--short", "--branch"),
            "window_blocks": WINDOW_BLOCKS, "block_interval": BLOCK_INTERVAL,
            "submission_sequence": SUBMISSIONS, "victim_index": VICTIM,
            "pinocchio": str(args.pinocchio), "verifier": str(args.verifier),
            "artifact": str(args.artifact),
        })
        status["tx_hash"] = experiment(args, directory, processes, event)
        status["status"] = "COMPLETED"
    except (Exception, KeyboardInterrupt) as error:
        status["error"] = str(error)
        event("run_failed", error=str(error))
        raise
    finally:
        status["finished_at"] = utc_now()
        status["wall_seconds"] = round(time.monotonic() - started, 6)
        status["process_exits_after_cleanup"] = {
            node: {"pid": process.pid, "returncode": process.poll()} for node, process in processes.items()
        }
        save_json(directory / "result.json", status)
        print(json.dumps(status, indent=2), flush=True)


if __name__ == "__main__":
    main()
