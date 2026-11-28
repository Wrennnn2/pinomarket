"""Local Pinomarket client and observer for one independently scheduled run."""
import json
import random
import re
import socket
import subprocess
import threading
import time
from contextlib import ExitStack
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def run(*args, timeout=60):
    result = subprocess.run([str(a) for a in args], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"{args[0]} failed")
    return result.stdout.strip()


def get(url, post=False):
    request = Request(url, data=b"{}" if post else None, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def dump(path, value):
    path.write_text(json.dumps(value, separators=(",", ":")) + "\n")


def free_ports():
    offsets = [i * 10 + j for i in range(5) for j in (0, 1)] + list(range(100, 105))
    for _ in range(100):
        base = random.randint(16000, 43000)
        with ExitStack() as stack:
            try:
                for offset in offsets:
                    sock = stack.enter_context(socket.socket())
                    sock.bind(("127.0.0.1", base + offset))
            except OSError:
                continue
            return base
    raise RuntimeError("Could not reserve node ports")


def rejection_reason(text):
    for keyword, reason in (("busy", "aion_busy"), ("capacity", "quota_exhausted"),
                            ("round", "admission_window"), ("sealed", "admission_window"),
                            ("quorum unavailable", "aion_quorum_unavailable")):
        if keyword in text.lower():
            return reason
    return "explicit_admission_refusal"


class Adapter:
    def __init__(self, ctx):
        self.ctx = ctx
        self.dir = ctx.private_dir / "network"
        self.logs = ctx.run_dir / "pinomarket"
        self.children = []
        self.mutex = threading.Lock()
        self.pending = {}
        self.locks = {}
        self.relay_header = None
        self.relay_seen = 0
        self.raw_relay = None
        self.lock_cursor = 0
        self.completed = 0
        self.last_open = (0, 0.0)
        self.queue_at = float("-inf")

    def cli(self, subcmd, *args, timeout=60):
        return run(self.ctx.pinocchio, "network", subcmd, "-dir", self.dir, *args, timeout=timeout)

    def start(self, log, subcmd, *arguments):
        with log.open("w") as output:
            proc = subprocess.Popen([str(a) for a in
                                     (self.ctx.pinocchio, "network", subcmd, *arguments)],
                                    stdout=output, stderr=subprocess.STDOUT)
        self.children.append(proc)
        return proc

    def setup(self):
        c = self.ctx
        self.logs.mkdir(parents=True)
        (self.logs / "submissions").mkdir()
        (self.logs / "receipts").mkdir()
        if c.count < 1 or c.mode not in ("direct", "registered"):
            raise ValueError("Unsupported Pinomarket configuration")
        self.base = free_ports()
        nonce = c.call("eth_getTransactionCount", [c.accounts[0], "pending"])
        prediction = run(c.cast, "compute-address", c.accounts[0], "--nonce", int(nonce, 16))
        self.market = re.findall(r"0x[0-9a-fA-F]{40}", prediction)[-1].lower()
        options = (["-direct-batch"] if c.mode == "direct" else ["-ordering", "aion", "-queue-capacity", "40"])
        self.cli("init", "-nodes", 5, "-threshold", 3, "-window-blocks", 16,
                 "-service-capacity", c.batch, "-block-interval", "300ms",
                 "-ingress", "software", "-evm", "-evm-listing", f"evm:{c.chain_id}:{self.market}",
                 "-extra-wallets", c.count, "-base-port", self.base, "-api-port", self.base + 100,
                 *options)
        manifest = json.loads((self.dir / "manifest.json").read_text())
        dump(self.logs / "manifest.json", manifest)
        self.peers = manifest["peers"]
        config = json.loads(self.cli("evm-config"))
        traders = [config["traders"][f"trader-{i}"].lower() for i in range(c.count)]
        self.order_by_trader = {address: i for i, address in enumerate(traders)}
        if len(self.order_by_trader) != c.count:
            raise ValueError("Independent trader addresses collide")
        dump(self.logs / "evm-config.json", config)
        artifact = c.root / "evm/out/Market.sol/BatchMarket.json"
        bytecode = json.loads(artifact.read_text())["bytecode"]["object"]
        args = run(c.cast, "abi-encode", "constructor(address[],address[],uint256)",
                   "[" + ",".join(traders) + "]", "[" + ",".join(config["signers"]) + "]", config["quorum"])
        deployment = {"from": c.accounts[0], "nonce": nonce, "data": bytecode + args[2:]}
        deployment["gas"] = c.call("eth_estimateGas", [deployment])
        tx_hash = c.call("eth_sendTransaction", [deployment])
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            receipt = c.call("eth_getTransactionReceipt", [tx_hash])
            if receipt:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("Market deployment receipt timed out")
        if (int(receipt["status"], 16) != 1 or receipt["contractAddress"].lower() != self.market
                or c.call("eth_getCode", [self.market, "latest"]) in ("0x", "0x0")):
            raise RuntimeError("Market deployment did not produce expected contract")
        dump(self.logs / "deployment.json", receipt)
        for i in range(5):
            self.start(self.logs / f"node-{i}.log", "node", "-config", self.dir / f"node{i}.json")
        self.cli("ready", "-timeout", "60s", timeout=65)
        relay_path = self.logs / "relay.log"
        self.relay = self.start(relay_path, "evm-relay", "-dir", self.dir, "-evm-rpc", c.rpc,
                                "-evm-market", self.market, "-relay-from", c.accounts[0],
                                "-relay-batches", c.count, "-timeout", "24h")
        self.raw_relay = relay_path.open()
        self.cli("open", "-timeout", "25s", timeout=30)
        deadline = time.monotonic() + 10
        while not all((get(p["api"] + "/progress?round_only=1").get("round") or {}).get("number") == 1
                      for p in self.peers):
            if time.monotonic() >= deadline:
                raise RuntimeError("Validators did not observe first round")
            time.sleep(0.05)
        if self.relay.poll() is not None:
            raise RuntimeError("EVM relay stopped during readiness checks")

    def submit(self, order_id):
        c = self.ctx
        peer = self.peers[0]
        c.event("rpc", order_id=order_id, peer=peer["id"], endpoint="/progress?round_only=1")
        # A fresh round observation is the first protocol RPC. The signed packet
        # and all later admissions use this round exactly once.
        state = get(peer["api"] + "/progress?round_only=1")
        round_info = state.get("round")
        if not round_info or (c.mode == "registered" and
                              (round_info["registered"] or state["height"] >= round_info["close_height"])):
            c.event("rejected", order_id=order_id, reason="admission_window", height=state["height"],
                    evidence="client_observed_closed_round")
            return
        number = round_info["number"]
        packet = self.logs / "submissions" / f"{order_id}-packet.json"
        ack = self.logs / "submissions" / f"{order_id}-ack.json"
        self.cli("prepare", "-owner", f"trader-{order_id}", "-round", number, "-nonce", 0,
                 "-kind", "buy", "-quantity", 100, "-limit", 90, "-out", packet)
        packet_id = json.loads(packet.read_text())["packet_id"]
        params = ["-entry", peer["id"]] if c.mode == "direct" else []
        try:
            self.cli("submit", "-packet", packet, "-out", ack, "-timeout", "20s", *params, timeout=24)
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            message = str(error)
            ack_data = json.loads(ack.read_text()) if ack.exists() else {}
            # Failing to collect q receipts can still result in registration.
            # We decide these cases once the committed round is final.
            responses = ack_data.get("node_errors") or {}
            all_refused = (len(responses) == 5 and all("HTTP " in e for e in responses.values())
                           and not ack_data.get("promises"))
            explicit = (("HTTP " in message and c.mode == "direct") or all_refused or
                        ("certify packet time:" in message and "HTTP " in message and not ack.exists()))
            details = dict(order_id=order_id, packet_id=packet_id, round=number, detail=message)
            if explicit:
                c.event("rejected", reason=rejection_reason(message), **details)
            else:
                with self.mutex:
                    c.event("uncertain", reason="missing_definitive_ack", partial_promises=len(ack_data.get("promises") or []),
                            **details)
                    self.pending[order_id] = (number, packet_id)
            return
        ack_data = json.loads(ack.read_text())
        if not (ack_data.get("accepted") if c.mode == "direct" else ack_data.get("quorum_obtained")):
            raise RuntimeError(f"Successful client exit without ACK for order {order_id}")
        c.event("accepted", order_id=order_id, packet_id=packet_id, round=number,
                evidence="single_entry_ack" if c.mode == "direct" else "verified_quorum_promises")

    def observe_locks(self, state):
        for lock in state["locks"]:
            number = lock["number"]
            members = [int(owner.removeprefix("trader-")) for owner in lock["owners"]]
            if number != self.lock_cursor + 1 or len(set(members)) != len(members):
                raise RuntimeError(f"Invalid committed lock {number}")
            for i, packet_id in zip(members, lock["packets"]):
                path = self.logs / "submissions" / f"{i}-packet.json"
                if not 0 <= i < self.ctx.count or json.loads(path.read_text())["packet_id"] != packet_id:
                    raise RuntimeError(f"Lock {number} includes a different envelope for order {i}")
            if len(lock["packets"]) != len(members):
                raise RuntimeError(f"Missing packet reference in lock {number}")
            self.locks[number] = (lock["lock_id"], members)
            self.ctx.event("batch", batch_id=number, members=members, height=lock["height"],
                           lock_id=lock["lock_id"], packet_ids=lock["packets"])
            self.lock_cursor = number
        for number in range(self.completed + 1, state["completed"] + 1):
            for i in self.locks[number][1]:
                self.ctx.event("decrypted", order_id=i, batch_id=number, evidence="committed_service")
            self.completed = number
        r = state.get("round") or {}
        known = state.get("registered", {})
        with self.mutex:
            for i, (number, packet_id) in list(self.pending.items()):
                if (known.get(f"trader-{i}:0") == packet_id or
                        any(i in members for _, members in self.locks.values())):
                    self.ctx.event("accepted", order_id=i, packet_id=packet_id,
                                   evidence="reconciled_from_consensus")
                elif self.ctx.mode == "registered" and (r.get("number", 0) > number
                        or (r.get("number") == number and r.get("registered"))):
                    self.ctx.event("terminated", order_id=i, packet_id=packet_id,
                                   reason="absent_from_final_registration")
                else:
                    continue
                del self.pending[i]

    def observe_relay(self):
        while True:
            offset = self.raw_relay.tell()
            line = self.raw_relay.readline()
            if not line.endswith("\n"):
                self.raw_relay.seek(offset)
                return
            line = line.strip()
            header = re.fullmatch(r"EVM batch (\d+) executed: lock=(0x\w+) tx=(0x\w+) block=(\d+) gas=(\d+)", line)
            if header:
                if self.relay_header:
                    raise RuntimeError("Relay omitted an order-results line")
                self.relay_header = header.groups()
                continue
            revert = re.search(r"EVM batch (\d+) reverted \((0x\w+)\)", line)
            if revert:
                number, tx = int(revert[1]), revert[2]
                if number not in self.locks:
                    self.raw_relay.seek(offset)
                    return
                rcpt = self.ctx.call("eth_getTransactionReceipt", [tx])
                if not rcpt or int(rcpt["status"], 16) != 0:
                    raise RuntimeError("Reported revert lacks an EVM failure receipt")
                dump(self.logs / "receipts" / f"{number}.json", rcpt)
                for i in self.locks[number][1]:
                    self.ctx.event("reverted", order_id=i, batch_id=number, tx_hash=tx)
                raise RuntimeError(line)
            if not line.startswith("[") or self.relay_header is None:
                if line:
                    raise RuntimeError(f"Unexpected relay output: {line[:400]}")
                continue
            number, lock_id, tx, block, gas = self.relay_header
            number = int(number)
            if number not in self.locks:
                self.raw_relay.seek(offset)
                return
            expected_lock, expected_members = self.locks[number]
            results = json.loads(line)
            members = [self.order_by_trader[order["trader"].lower()] for order in results]
            if (members != expected_members or lock_id[2:].lower() != expected_lock.lower()
                    or number != self.relay_seen + 1):
                raise RuntimeError(f"Receipt for batch {number} disagrees with committed lock")
            # The relay verified each receipt event against the committee certificate.
            # Persist the independent RPC copy so these checks can also be replayed.
            receipt = self.ctx.call("eth_getTransactionReceipt", [tx])
            if (int(receipt["status"], 16) != 1 or receipt["to"].lower() != self.market
                    or receipt["transactionHash"].lower() != tx.lower()
                    or int(receipt["blockNumber"], 16) != int(block)
                    or int(receipt["gasUsed"], 16) != int(gas)):
                raise RuntimeError(f"Unexpected EVM receipt for batch {number}")
            for i, order in zip(members, results):
                if order["nonce"] != 0 or order["status"] not in ("swapped", "skipped"):
                    raise RuntimeError(f"Invalid terminal event for order {i}")
                self.ctx.event(order["status"], order_id=i, batch_id=number, tx_hash=tx,
                               block=int(block), batch_gas_used=int(gas), result=order)
            dump(self.logs / "receipts" / f"{number}.json", receipt)
            self.relay_seen = number
            self.relay_header = None

    def poll(self):
        state = get(self.peers[0]["api"] + f"/progress?after={self.lock_cursor}")
        self.observe_locks(state)
        self.observe_relay()
        now = time.monotonic()
        if self.ctx.mode == "registered":
            if now >= self.queue_at + 1:
                self.ctx.event("queue", length=state["queue_length"], height=state["height"])
                self.queue_at = now
            r = state.get("round") or {}
            if r.get("registered") and (r["number"] != self.last_open[0] or now - self.last_open[1] >= 2):
                self.last_open = (r["number"], now)
                try:
                    get(self.peers[0]["api"] + "/open", post=True)
                except HTTPError as err:
                    detail = err.read().decode()
                    if err.code not in (409, 503) or not any(marker in detail.lower() for marker in
                            ("already exists", "already open", "already in cache", "previous round still open")):
                        raise RuntimeError(f"Could not open next registration: {detail}") from err
        if any(p.poll() is not None for p in self.children[:-1]):
            raise RuntimeError("Validator exited during observation; see node logs")
        if self.relay.poll() is not None and self.relay_seen != self.ctx.count:
            raise RuntimeError("Relay exited early; see relay.log")

    def close(self):
        for process in reversed(self.children):
            if process.poll() is None:
                process.terminate()
        for process in self.children:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if self.raw_relay:
            self.raw_relay.close()
