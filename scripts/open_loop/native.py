"""Adapter for the pinned Shutter/Primev native stack on its provisioned loopback chains."""
import json
import os
import signal
import subprocess
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

HTTP = build_opener(ProxyHandler({}))
SEQUENCER = "http://127.0.0.1:18545"
BIDDER = "http://127.0.0.1:13523"
PROVIDER = "http://127.0.0.1:13623"


def hex_id(value):
    return "0x" + value.lower().removeprefix("0x")


def fetch(url, payload=None, timeout=5):
    request = Request(url, None if payload is None else json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    with HTTP.open(request, timeout=timeout) as response:
        return json.load(response)


def local_env():
    bypass = ",".join(filter(None, (os.getenv("NO_PROXY", os.getenv("no_proxy", "")), "127.0.0.1", "localhost")))
    return dict(os.environ, NO_PROXY=bypass, no_proxy=bypass)


def cli(*args):
    # Some commands contain a disposable private key. Never print their argv.
    result = subprocess.run([str(a) for a in args], capture_output=True, text=True, timeout=60, env=local_env())
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} {args[1]} failed (status {result.returncode})")
    return result.stdout.strip()


def save(path, data):
    path.write_text(json.dumps(data, separators=(",", ":")) + "\n")


class Adapter:
    def __init__(self, ctx):
        self.ctx = ctx
        self.work = Path(os.getenv("PRIMEV_NATIVE_WORK", ctx.root / "runs/primev-native")).resolve()
        self.devnet = Path(os.getenv("PRIMEV_NATIVE_ENV", ctx.root / "runs/primev-native-env")).resolve()
        self.logs = ctx.run_dir / "native"
        self.private_logs = self.work / "run-logs" / f"{ctx.run_dir.parent.name}-{ctx.run_dir.name}-{time.time_ns()}"
        self.proc = None
        self.streams = {}
        self.order_ids = {}
        self.by_batch = {}
        self.executions = defaultdict(dict)
        self.votes = defaultdict(dict)
        self.waiting = {}
        self.published = {}
        self.proven = set()
        self.last_tick = None
        self.trace = None

    def make_market(self, wallets):
        c = self.ctx
        traders = [w["address"] for w in wallets]
        if len(set(traders)) != c.count:
            raise RuntimeError("Native wallet generation did not produce distinct addresses")
        bytecode = json.loads((c.root / "evm/out/Market.sol/DirectMarket.json").read_text())["bytecode"]["object"]
        args = cli(c.cast, "abi-encode", "constructor(address[])", "[" + ",".join(traders) + "]")
        deploy = {"from": c.accounts[0], "data": bytecode + args[2:]}
        deploy["gas"] = c.call("eth_estimateGas", [deploy])
        deployment = c.call("eth_sendTransaction", [deploy])
        for _ in range(300):
            receipt = c.call("eth_getTransactionReceipt", [deployment])
            if receipt is not None:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("Native market deployment timed out")
        if int(receipt["status"], 16) != 1 or not receipt.get("contractAddress"):
            raise RuntimeError("DirectMarket deployment reverted")
        self.market = receipt["contractAddress"].lower()
        if c.call("eth_getCode", [self.market, "latest"]) in ("0x", "0x0"):
            raise RuntimeError("DirectMarket has no bytecode")
        save(self.logs / "deployment.json", receipt)

    def presign(self, wallet):
        c = self.ctx
        address = wallet["address"].lower()
        c.call("anvil_setBalance", [address, hex(10**18)])
        raw = cli(c.cast, "mktx", self.market, "swap(bool,uint256,uint256)", "true", "100", "90",
                  "--private-key", wallet["private_key"], "--nonce", "0", "--chain", c.chain_id,
                  "--gas-limit", "150000", "--gas-price", "2000000000", "--legacy", "--rpc-url", c.rpc)
        return address, hex_id(raw), hex_id(cli(c.cast, "keccak", raw))

    def setup(self):
        c = self.ctx
        self.logs.mkdir(parents=True)
        self.trace = (self.logs / "protocol-trace.jsonl").open("x", buffering=1)
        (self.logs / "receipts").mkdir()
        self.private_logs.mkdir(parents=True, mode=0o700)
        ready = json.loads((self.devnet / "ready.json").read_text())
        if c.rpc != ready["execution_rpc"] or len(ready["providers"]) != 3:
            raise RuntimeError("Native execution RPC or provider configuration does not match the devnet")
        self.providers = {hex_id(p) for p in ready["providers"].values()}
        wallets = json.loads(cli(c.cast, "wallet", "new", "--number", c.count, "--json"))
        self.make_market(wallets)
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.orders = list(pool.map(self.presign, wallets))
        self.order_ids = {h: i for i, (_, _, h) in enumerate(self.orders)}
        self.topic = hex_id(cli(c.cast, "keccak", "Swapped(address,bool,uint256,uint256)"))
        save(self.logs / "orders.json", [{"order_id": i, "trader": a, "tx_hash": h}
                                          for i, (a, _, h) in enumerate(self.orders)])
        env = dict(local_env(), PRIMEV_BOOTNODE_ADDR="127.0.0.1:13512", PRIMEV_MAX_BID_ORDERS=str(c.batch), PRIMEV_LOG_DIR=str(self.private_logs))
        c.call("anvil_setIntervalMining", [1])
        with (self.private_logs / "up.log").open("w") as output:
            self.proc = subprocess.Popen([str(c.root / "scripts/primev-native.sh"), "up", str(self.work),
                                          str(self.devnet / "config")], env=env, start_new_session=True,
                                         stdout=output, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 240
        last = "startup"
        while time.monotonic() < deadline:
            self.check_process()
            try:
                topology = fetch(BIDDER + "/v1/debug/topology")["topology"]
                peers = {hex_id(a) for a in topology.get("connected_providers", [])}
                valid = fetch(BIDDER + "/v1/bidder/get_valid_providers").get("validProviders", [])
                if self.providers <= peers and self.providers <= {hex_id(p) for p in valid}:
                    key = cli(c.cast, "call", "--rpc-url", c.rpc, ready["shutter"]["KeyBroadcast"],
                              "getEonKey(uint64)(bytes)", ready["shutter_eon"])
                    last = "eon key"
                    if key.startswith("0x") and len(key) > 2 and int(key, 16):
                        break
                else:
                    last = "three connected registered providers"
            except (OSError, KeyError, ValueError, RuntimeError) as err:
                last = str(err)
            time.sleep(0.5)
        else:
            raise RuntimeError(f"Native readiness timeout: {last}")
        for name in ("sequencer", "keyper-1", "keyper-2", "keyper-3"):
            self.streams[name] = (self.private_logs / f"{name}.log").open(errors="replace")
        # Align the start to reproducibly different phases across the three repeats.
        repeat = int(getattr(c, "repeat", 1))
        desired = {1: 1.0, 2: 4.0, 3: 7.0}[repeat]
        deadline = time.monotonic() + 22
        while time.monotonic() < deadline:
            self.check_process()
            self.observe_logs()
            phase = None if self.last_tick is None else (time.time_ns() - self.last_tick) / 1e9
            if phase is not None and desired <= phase < desired + 0.15:
                break
            time.sleep(0.025)
        else:
            raise RuntimeError("Could not observe native bid timer phase")
        save(self.logs / "ready.json", {"bidder_topology": topology, "valid_providers": valid,
             "eon_key": key, "repeat": repeat, "last_tick_wall_ns": self.last_tick,
             "setup_complete_wall_ns": time.time_ns(), "setup_phase_s": phase,
             "execution_rpc": c.rpc, "execution_block_interval_s": 1, "max_bid_orders": c.batch,
             "pinned_contracts": ready, "pg_backend": ready.get("pg_backend", "unspecified"),
             "private_log_directory_name": self.private_logs.name})

    def submit(self, order_id):
        _, raw, h = self.orders[order_id]
        c = self.ctx
        c.event("rpc", order_id=order_id, tx_hash=h, endpoint="eth_sendRawTransaction")
        try:
            response = fetch(SEQUENCER, {"jsonrpc": "2.0", "method": "eth_sendRawTransaction",
                             "params": [raw], "id": order_id + 1}, timeout=15)
        except (OSError, ValueError) as err:
            c.event("uncertain", order_id=order_id, tx_hash=h, reason=str(err))
            return
        if response.get("error"):
            err = response["error"]
            c.event("rejected", order_id=order_id, tx_hash=h, reason=err.get("message"), rpc_error=err)
        elif hex_id(response["result"]) == h:
            c.event("accepted", order_id=order_id, tx_hash=h, ack="sequencer stored encrypted transaction")
        else:
            raise RuntimeError("Sequencer ACK returned inconsistent transaction hash")

    def check_process(self):
        if self.proc.poll() is not None:
            raise RuntimeError(f"Native stack exited with status {self.proc.returncode}; see {self.private_logs}")

    def observe_logs(self):
        for name, stream in self.streams.items():
            while True:
                offset = stream.tell()
                line = stream.readline()
                if not line.endswith("\n"):
                    stream.seek(offset)
                    break
                if line.startswith("OPEN_LOOP "):
                    self.observe(name, line.split())

    def observe(self, name, fields):
        _, kind, stamp, *values = fields
        self.trace.write(json.dumps({"source": name, "fields": fields}) + "\n")
        if kind == "tick":
            self.last_tick = int(stamp)
            return
        if kind == "expired":
            h = hex_id(values[0])
            self.ctx.event("terminated", order_id=self.order_ids[h], tx_hash=h,
                           reason="sequencer_inclusion_window_expired", source_wall_ns=int(stamp))
            return
        block, *proof, hashes = values
        ordered = tuple(hex_id(v) for v in hashes.split(","))
        members = [self.order_ids[h] for h in ordered]
        batch_id = f"{block}-{ordered[0]}"
        if kind == "bid":
            self.by_batch[batch_id] = ordered
            self.ctx.event("batch", batch_id=batch_id, members=members, tx_hashes=ordered,
                           target_block=int(block), source_wall_ns=int(stamp))
        elif kind == "vote":
            scope, provider, digest, signature = proof
            provider = hex_id(provider)
            if self.by_batch.get(batch_id) != ordered or provider not in self.providers:
                raise RuntimeError("Keyper evidence disagrees with emitted bid or configured providers")
            key = (batch_id, name, scope)
            self.votes[key][provider] = {"digest": digest, "signature": signature}
            if set(self.votes[key]) == self.providers and batch_id not in self.proven:
                self.proven.add(batch_id)
                self.ctx.event("batch_evidence", batch_id=batch_id, members=members, tx_hashes=ordered,
                               keyper=name, bid_scope=scope, providers=sorted(self.providers),
                               signed_votes=self.votes[key], source_wall_ns=int(stamp))
                for h in ordered:
                    self.waiting[h] = batch_id

    def relay(self):
        for h, batch in list(self.waiting.items()):
            try:
                result = fetch(PROVIDER + "/v1/provider/get_decrypted_transaction?tx_hash=" + h[2:])
            except HTTPError as exc:
                body = exc.read().decode(errors="replace")
                if exc.code == 404 or "status 404" in body:
                    continue
                raise RuntimeError(f"Provider decryption query failed: {body}") from exc
            raw = hex_id(result.get("decryptedTransaction") or "")
            if raw == "0x":
                continue
            if raw != self.orders[self.order_ids[h]][1]:
                raise RuntimeError(f"Provider returned different signed transaction for {h}")
            self.ctx.event("decrypted", order_id=self.order_ids[h], tx_hash=h, batch_id=batch,
                           evidence="provider_release")
            if hex_id(self.ctx.call("eth_sendRawTransaction", [raw])) != h:
                raise RuntimeError("Execution RPC returned different transaction hash")
            self.published[h] = batch
            del self.waiting[h]

    def receipts(self):
        for h, batch in list(self.published.items()):
            receipt = self.ctx.call("eth_getTransactionReceipt", [h])
            if not receipt:
                continue
            oid = self.order_ids[h]
            trader = self.orders[oid][0]
            if (hex_id(receipt["transactionHash"]) != h or receipt["to"].lower() != self.market
                    or receipt["from"].lower() != trader):
                raise RuntimeError("Native transaction receipt targets different order")
            status = int(receipt["status"], 16)
            outcome = "reverted"
            if status == 1:
                events = [log for log in receipt["logs"] if log["address"].lower() == self.market
                          and log["topics"] and log["topics"][0].lower() == self.topic]
                if len(events) != 1 or len(events[0]["topics"]) != 2 or hex_id(events[0]["topics"][1][-40:]) != trader:
                    raise RuntimeError("Native receipt lacks the expected trader's swap")
                data = bytes.fromhex(events[0]["data"][2:])
                if (len(data) != 96 or int.from_bytes(data[:32], "big") != 1
                        or int.from_bytes(data[32:64], "big") != 100 or int.from_bytes(data[64:], "big") < 90):
                    raise RuntimeError("Native swap event disagrees with pre-signed order")
                outcome = "swapped"
            block = int(receipt["blockNumber"], 16)
            index = int(receipt["transactionIndex"], 16)
            target = int(batch.split("-", 1)[0])
            self.executions[batch][h] = (block, index)
            self.ctx.event(outcome, order_id=oid, batch_id=batch, tx_hash=h, block=block, index=index,
                           target_block=target, included_in_target=(block == target))
            save(self.logs / "receipts" / (h + ".json"), receipt)
            del self.published[h]

    def poll(self):
        self.check_process()
        self.observe_logs()
        self.relay()
        self.receipts()

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(timeout=5)
        for stream in self.streams.values():
            stream.close()
        if self.trace:
            self.trace.close()
            checks = {}
            for batch, expected in self.by_batch.items():
                observed = self.executions[batch]
                ordered = sorted(observed, key=observed.get)
                target = int(batch.split("-", 1)[0])
                complete = len(ordered) == len(expected)
                checks[batch] = {"target_block": target, "bid_order": expected, "evm_order": ordered,
                                 "evm_positions": observed, "all_have_receipts": complete,
                                 "all_in_target_block": all(observed[h][0] == target for h in expected) if complete else None,
                                 "same_relative_order": list(expected) == ordered if complete else None}
            save(self.logs / "inclusion-checks.json", checks)
