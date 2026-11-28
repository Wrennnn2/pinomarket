"""Reproduce the two registered B=8 sensitivity runs, using the original driver."""
from pathlib import Path
from types import SimpleNamespace
import json
import os
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "scripts/open_loop"))
import pinomarket
import run


class ShortWindow(pinomarket.Adapter):
    def cli(self, subcmd, *args, timeout=60):
        if subcmd == "init":
            args = list(args)
            index = args.index("-window-blocks") + 1
            if args[index] != 16 or self.ctx.mode != "registered":
                raise ValueError("Expected the baseline 16-block registration window")
            args[index] = 8
        return super().cli(subcmd, *args, timeout=timeout)


def read(path):
    return json.loads(path.read_text())


def main():
    os.chdir(ROOT)
    baseline = ROOT / "runs/open-loop/matrix"
    for tool in ("anvil", "cast", "forge"):
        os.environ[tool.upper()] = str(ROOT / ".tools/foundry-npm" / tool)
    os.environ["PINOCCHIO"] = str(ROOT / "bin/pinocchio")
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
    os.environ["PATH"] = os.pathsep.join([str(ROOT / ".tools/go/bin"),
                                         str(ROOT / ".tools/foundry-npm"), os.environ["PATH"]])
    for case in run.PILOTS:
        if not any(read(m).get("valid") for m in (baseline / run.name(case)).glob("attempt-*/metrics.json")):
            raise RuntimeError("Baseline pilot incomplete")
    pinomarket.Adapter = ShortWindow
    for rate in ("1.60", "0.30"):
        case = ("registered", 8, rate)
        original = baseline / run.name(case) / "attempt-001"
        original_env = read(original / "environment.json")
        for tool, info in original_env["tools"].items():
            if run.sha256_file(os.environ[tool.upper()]) != info["sha256"]:
                raise RuntimeError(f"Different baseline binary: {tool}")
        attempt = run.run_one(HERE / "results", case, SimpleNamespace(
            warmup=60, measurement=180, drain=180, smoke=False))
        if (attempt / "trace.csv").read_bytes() != (original / "trace.csv").read_bytes():
            raise RuntimeError("Arrival schedule differs from baseline")
        old = read(original / "pinomarket/manifest.json")["policy"].copy()
        new = read(attempt / "pinomarket/manifest.json")["policy"].copy()
        # Session-specific listing may change if the local deployment address changes.
        old.pop("evm_listing")
        new.pop("evm_listing")
        if old.pop("window_blocks") != 16 or new.pop("window_blocks") != 8 or old != new:
            raise RuntimeError("Unexpected protocol policy difference")
        print(f"Verified W=8 policy and matched trace: {attempt}", flush=True)


if __name__ == "__main__":
    main()
