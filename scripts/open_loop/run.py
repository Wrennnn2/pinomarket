#!/usr/bin/env python3
"""Run the one-repeat open-loop matrix on isolated local chains."""
import argparse
import concurrent.futures
import contextlib
import csv
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request

from analyze import analyze_run

ROOT = Path(__file__).resolve().parents[2]
PILOTS = [(mode, 8, "0.30") for mode in ("direct", "registered", "shutter")]
MATRIX = PILOTS.copy()
for k, (batch, rate) in enumerate((b, r) for r in ("0.30", "0.80", "1.60", "0.40") for b in (4,8,16)
                                  if r != "0.40" or b == 4):
    modes = ["direct", "registered", "shutter"]
    for mode in modes[k % 3:] + modes[:k % 3]:
        if (mode, batch, rate) not in MATRIX:
            MATRIX.append((mode, batch, rate))

TERMINAL = {"swapped", "reverted", "skipped", "rejected", "terminated"}
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + "\n")


def call(url, method, params):
    data = json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data, {"Content-Type":"application/json"})
    with LOCAL.open(req, timeout=5) as response:
        reply = json.load(response)
    if "error" in reply:
        raise ValueError(f"{method}: {reply['error']}")
    return reply["result"]


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def environment(ctx):
    tools = {}
    for name in ("anvil", "cast", "forge", "pinocchio"):
        path = getattr(ctx, name)
        tools[name] = {"sha256": sha256_file(path)}
        if name != "pinocchio":
            tools[name]["version"] = subprocess.check_output([path, "--version"], text=True).strip()
    sources = subprocess.check_output(["git", "ls-files", "--modified", "--others", "--exclude-standard"],
                                      cwd=ROOT, text=True).splitlines()
    relevant = [p for p in sources if p.startswith(("scripts/", "internal/", "evm/", "cmd/"))]
    info = {"tools": tools, "python": sys.version, "kernel": platform.release(),
            "os": platform.mac_ver()[0] or platform.platform(), "arch": platform.machine(),
            "cpu_count": os.cpu_count(), "source_sha256": {p: sha256_file(ROOT/p) for p in relevant if (ROOT/p).is_file()}}
    if sys.platform == "darwin":
        for key in ("hw.model", "machdep.cpu.brand_string", "hw.memsize"):
            result = subprocess.run(["sysctl","-n",key], capture_output=True, text=True)
            if result.returncode == 0:
                info[key] = result.stdout.strip()
    return info


def trace(rate, duration):
    speed = Fraction(rate)
    return [float(i/speed) for i in range(math.ceil(speed*duration))]


def binary(name, fallback):
    return os.path.abspath(os.environ.get(name.upper()) or shutil.which(name) or fallback)


class Context:
    def __init__(self, cfg, run_dir, private_dir, stream):
        self.__dict__.update(cfg)
        self.root, self.run_dir, self.private_dir = ROOT, run_dir, private_dir
        for name in ("anvil", "cast", "forge"):
            setattr(self, name, binary(name, ROOT/".tools"/"foundry"/name))
        self.pinocchio = binary("pinocchio", ROOT/"bin"/"pinocchio")
        self.start = None
        self.stream = stream
        self.lock = threading.Lock()
        self.terminal = set()
        self.ended = False

    def call(self, method, params=()):
        return call(self.rpc, method, params)

    def event(self, kind, **fields):
        with self.lock:
            if self.ended:
                return
            now = 0.0 if self.start is None else time.monotonic()-self.start
            self.stream.write(json.dumps(dict(t=now, kind=kind, **fields), allow_nan=False)+"\n")
            if kind in TERMINAL:
                self.terminal.add(fields["order_id"])
            if kind == "end":
                self.ended = True


@contextlib.contextmanager
def execution_chain(ctx):
    chain = None
    try:
        if ctx.mode == "shutter":
            ctx.rpc = "http://127.0.0.1:18546"
        else:
            with socket.socket() as s:
                s.bind(("127.0.0.1",0))
                port = s.getsockname()[1]
            ctx.rpc = f"http://127.0.0.1:{port}"
            args = [ctx.anvil, "--host", "127.0.0.1", "--port", str(port), "--chain-id", "31337",
                    "--block-time", "1", "--hardfork", "cancun", "--gas-limit", "60000000","--silent"]
            with (ctx.run_dir/"anvil.log").open("wb") as log:
                chain = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
        for _ in range(50):
            try:
                ctx.chain_id = int(ctx.call("eth_chainId"),16)
                break
            except OSError:
                if ctx.mode == "shutter" or chain.poll() is not None:
                    raise
                time.sleep(0.1)
        ctx.accounts = ctx.call("eth_accounts")
        if ctx.chain_id != 31337 or not ctx.call("web3_clientVersion").lower().startswith("anvil"):
            raise ValueError("expected local Anvil chain 31337")
        # Native setup may temporarily accelerate mining for key provisioning.
        ctx.call("anvil_setIntervalMining",[1])
        latest = ctx.call("eth_getBlockByNumber",["latest",False])
        if int(latest["gasLimit"],16) != 60000000:
            raise ValueError("execution gas limit differs from configured 60000000")
        yield
    finally:
        if chain is not None and chain.poll() is None:
            chain.terminate()
            try:
                chain.wait(5)
            except subprocess.TimeoutExpired:
                chain.kill()
                chain.wait()


def measure(ctx, adapter, planned):
    stopped = threading.Event()
    faults = []
    def fail(where):
        faults.append(where + "\n" + traceback.format_exc())
        stopped.set()
    def poll():
        try:
            while not stopped.is_set():
                adapter.poll()
                stopped.wait(0.20)
        except Exception:
            fail("observer")
    def submit(i):
        try:
            ctx.event("dispatch", order_id=i)
            adapter.submit(i)
        except Exception:
            ctx.event("uncertain", order_id=i, reason="client exception")
            fail(f"submit order {i}")
    ctx.start = time.monotonic()
    observer = threading.Thread(target=poll, name="protocol-observer", daemon=True)
    observer.start()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=32)
    i = sample = 0
    stop = ctx.warmup_s + ctx.measurement_s
    try:
        while not stopped.is_set():
            t = time.monotonic() - ctx.start
            if t >= stop + ctx.drain_s:
                break
            # Submit each logical order once. Polling and client RPCs run separately.
            while i < len(planned) and t >= planned[i]:
                pool.submit(submit, i)
                i += 1
            if t >= sample:
                ctx.event("sample", scheduled_s=sample)
                sample = int(t)+1
            if t >= stop and len(ctx.terminal) == len(planned):
                break
            next_t = min(sample, planned[i] if i < len(planned) else stop+ctx.drain_s)
            stopped.wait(min(.1, max(0,next_t-(time.monotonic()-ctx.start))))
    finally:
        # Freeze the observation cutoff before waiting on any in-flight requests.
        stopped.set()
        ctx.event("end", run_status="failed" if faults or sys.exc_info()[0] else "complete")
        observer.join(30)
        pool.shutdown(wait=True, cancel_futures=True)
    if faults or observer.is_alive():
        raise RuntimeError("\n".join(faults) or "observer failed to stop")


def name(case):
    return "%s-B%s-load%s" % case


def run_one(base, case, args):
    mode, batch, rate = case
    folder = base/name(case)
    folder.mkdir(parents=True,exist_ok=True)
    previous = sorted(folder.glob("attempt-*"))
    for path in previous:
        if (path/"metrics.json").exists() and json.loads((path/"metrics.json").read_text()).get("valid"):
            return path
    run_dir = folder/f"attempt-{len(previous)+1:03d}"
    run_dir.mkdir()
    cfg = dict(mode=mode,batch=batch,rate=float(rate),repeat=1,pilot=(case in PILOTS and not args.smoke),warmup_s=args.warmup,
               measurement_s=args.measurement,drain_s=args.drain, receipt_audit=1, block_interval_s=1,
               clients=32, swap={"buy":True,"amount_in":100,"min_out":90},chain_id=31337,gas_limit=60000000,
               start_utc=datetime.now(timezone.utc).isoformat(),host=platform.platform())
    planned = trace(rate,args.warmup+args.measurement)
    cfg["count"] = len(planned)
    cfg["base_commit"] = subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    with (run_dir/"trace.csv").open("w", newline="") as f:
        w=csv.writer(f); w.writerow(["order_id","planned_s"]); w.writerows(enumerate(planned))
    cfg["trace_sha256"] = hashlib.sha256((run_dir/"trace.csv").read_bytes()).hexdigest()
    write_json(run_dir/"config.json",cfg)
    print(f"{name(case)} {run_dir.name} preparing",flush=True)
    with (run_dir/"events.jsonl").open("w", buffering=1) as events, tempfile.TemporaryDirectory(prefix="pino-open-") as tmp:
        ctx=Context(cfg,run_dir,Path(tmp),events)
        try:
            write_json(run_dir/"environment.json", environment(ctx))
            module=importlib.import_module("native" if mode=="shutter" else "pinomarket")
            with execution_chain(ctx):
                adapter=module.Adapter(ctx)
                try:
                    adapter.setup()
                    print(f"{name(case)} measurement driver started",flush=True)
                    measure(ctx,adapter,planned)
                    from receipts import capture_chain_state
                    capture_chain_state(ctx)
                finally:
                    adapter.close()
        except Exception:
            (run_dir/"failure.txt").write_text(traceback.format_exc())
            ctx.event("end",run_status="failed")
    m=analyze_run(run_dir)
    print(name(case), m["valid"], m.get("errors"), flush=True)
    if not m["valid"]:
        raise RuntimeError(f"run requires inspection: {run_dir}")
    return run_dir


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--scope",choices=("pilots","matrix","one"),default="pilots")
    p.add_argument("--mode",choices=("direct","registered","shutter"))
    p.add_argument("--batch",type=int,choices=(4,8,16))
    p.add_argument("--rate",choices=("0.30","0.40","0.80","1.60"))
    p.add_argument("--smoke",action="store_true",help="short engineering run, use a separate output tree")
    a=p.parse_args()
    a.warmup,a.measurement,a.drain=(5,20,25) if a.smoke else (60,180,180)
    a.output=a.output.resolve()
    a.output.mkdir(parents=True,exist_ok=True)
    manifest=a.output/"matrix.json"
    spec={"smoke":a.smoke,"base_commit":subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip(),
          "cases":MATRIX,"warmup_s":a.warmup,"measurement_s":a.measurement,"drain_s":a.drain}
    if manifest.exists() and json.loads(manifest.read_text())!=json.loads(json.dumps(spec)):
        p.error("output contains an incompatible matrix")
    write_json(manifest,spec)
    cases=PILOTS if a.scope=="pilots" else MATRIX
    if a.scope=="one":
        case=(a.mode,a.batch,a.rate)
        if case not in MATRIX:
            p.error("choose a matrix configuration")
        cases=[case]
    for case in cases:
        if case not in PILOTS and not a.smoke:
            for pilot in PILOTS:
                path=a.output/name(pilot)
                if not any(json.loads(x.read_text()).get("valid") for x in path.glob("attempt-*/metrics.json")):
                    p.error("all three pilots must pass first")
        run_one(a.output,case,a)
    return 0


if __name__=="__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    raise SystemExit(main())
