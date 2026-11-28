import csv
import json
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from analyze import aggregate, analyze_run
from receipts import audit_native_votes, audit_receipts, BATCH, SWAPPED


def event(t, kind, order_id=None, **extra):
    e = dict(t=t,kind=kind,**extra)
    if order_id is not None:
        e["order_id"] = order_id
    return e


class ReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "run"
        self.root.mkdir()

    def fixture(self, events, mode="direct", times=(0,1,2,3)):
        config = dict(mode=mode,batch=4,count=len(times),rate=1,warmup_s=1,measurement_s=3,drain_s=3,repeat=1)
        (self.root/"config.json").write_text(json.dumps(config))
        (self.root/"trace.csv").write_text("order_id,planned_s\n"+"".join(f"{i},{t}\n" for i,t in enumerate(times)))
        scheduled = [event(t,k,i) for i,t in enumerate(times) for k in ("dispatch","rpc")]
        # Concurrent JSONL appends are not guaranteed to be in timestamp order.
        (self.root/"events.jsonl").write_text("".join(json.dumps(e)+"\n" for e in reversed(scheduled+events)))

    def read(self,name):
        with (self.root/name).open() as stream:
            return list(csv.DictReader(stream))

    def test_time_windows_uncertain_and_late_settlement(self):
        self.fixture([event(0.8,"batch",batch_id="0",members=[0]), event(1,"swapped",0),
                      event(1.2,"uncertain",1), event(3,"batch",batch_id="1",members=[1]),
                      event(3.2,"accepted",1),event(4,"swapped",1),event(2.5,"uncertain",2),
                      event(4.2,"rejected",3,reason="ingress_busy"), event(7,"end",run_status="complete")])
        m = analyze_run(self.root)
        self.assertTrue(m["valid"],m["errors"])
        self.assertEqual(m["window_swaps"],1)
        self.assertEqual(m["cohort_swaps"],1)
        self.assertEqual(m["planned"],3)
        self.assertEqual(m["mean_wait_s"],3)
        self.assertEqual(m["drain_swaps"],1)
        self.assertEqual((m["unknown"],m["refused"],m["pending"]),(1,1,1))
        self.assertEqual(m["measured_batches"],1)
        self.assertEqual(self.read("orders.csv")[2]["outcome"],"admission_unknown")
        at3 = next(r for r in self.read("backlog.csv") if float(r["t"]) == 3)
        self.assertEqual((at3["accepted_pending"],at3["admission_unknown"]),("1","2"))

    def test_native_evidence_and_expiry(self):
        events = [event(1.1,"accepted",1),event(2.1,"batch",batch_id="bid0",members=[0]),
                  event(2.2,"batch_evidence",batch_id="bid0",providers=["A","B","C"]),
                  event(2.3,"swapped",0),event(2.4,"terminated",1,reason="expired"),
                  event(2.7,"batch",batch_id="bid2",members=[2]),event(7,"end",run_status="complete")]
        self.fixture(events,"shutter")
        m = analyze_run(self.root)
        self.assertTrue(m["valid"],m["errors"])
        self.assertEqual((m["terminated"],m["refused"],m["pending"]),(1,0,2))
        events[2]["providers"] = ["0xa","A","B"]
        self.fixture(events,"shutter")
        self.assertFalse(analyze_run(self.root)["valid"])

    def test_repeated_native_bid(self):
        self.fixture([event(1.5,"batch",batch_id="a",members=[0]),
                      event(2.0,"batch",batch_id="b",members=[0]),
                      event(2.1,"batch_evidence",batch_id="b",providers=["A","B","C"]),
                      event(2.5,"swapped",0,batch_id="b"),event(7,"end",run_status="complete")],"shutter")
        result = analyze_run(self.root)
        self.assertTrue(result["valid"],result["errors"])
        self.assertEqual(result["measured_batches"],2)
        self.assertEqual(self.read("orders.csv")[0]["batch_id"],"b")

    def receipt_fixture(self, mode):
        folder = self.root/("native" if mode == "shutter" else "pinomarket")
        (folder/"receipts").mkdir(parents=True)
        word = lambda n: "0x" + f"{n:064x}"
        trader, market = "0x"+"e"*40, "0x"+"f"*40
        tx, block_hash, lock = word(19), word(20), word(21)
        bid = "1"
        batch = dict(batch_id=bid,members=[0],tx_hashes=[tx],lock_id=lock)
        events = [event(1.2,"batch",**batch),event(1.5,"swapped",0,batch_id=bid,tx_hash=tx),
                  event(7,"end",run_status="complete")]
        self.fixture(events,mode,times=(1,))
        def write(p, value):
            p.write_text(json.dumps(value))
        cfg = json.loads((self.root/"config.json").read_text())
        write(self.root/"config.json", {**cfg,"swap":{"buy":True,"amount_in":100,"min_out":90}})
        write(folder/"deployment.json", dict(contractAddress=market,status="0x1",blockNumber="0x1"))
        log = dict(blockNumber="0x2",blockHash=block_hash,transactionHash=tx,
                   transactionIndex="0x0",logIndex="0x0",address=market)
        swap = {**log,"topics":[SWAPPED,word(int(trader,16))],
                "data":"0x"+"".join(f"{n:064x}" for n in (1,100,99))}
        logs = [swap]
        if mode == "shutter":
            write(folder/"orders.json",[dict(order_id=0,trader=trader,tx_hash=tx)])
        else:
            write(folder/"evm-config.json",dict(traders={"trader-0":trader}))
            logs.append({**log,"topics":[BATCH,word(1),lock],"data":"0x","logIndex":"0x1"})
        receipt = {**{k:log[k] for k in ("blockNumber","blockHash","transactionHash","transactionIndex")},
                   "to":market,"from":trader,"status":"0x1","logs":logs}
        write(folder/"receipts"/"test.json",receipt)
        snapshot = dict(market=market,block=2,block_hash=block_hash,logs=logs,extra_receipts=[],
                        reserve_quote=1000100,reserve_asset=999901,balances={trader:[999900,99]})
        write(folder/"chain-snapshot.json",snapshot)
        return folder,receipt,snapshot

    def test_batch_receipt_replay(self):
        folder,receipt,snapshot = self.receipt_fixture("direct")
        self.assertEqual(audit_receipts(self.root)["verified_swaps"],1)
        receipt["logs"][1]["logIndex"] = "0x0"
        (folder/"receipts"/"test.json").write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError,"duplicate block log index"):
            audit_receipts(self.root)

    def test_native_receipt_and_balances(self):
        folder,receipt,snapshot = self.receipt_fixture("shutter")
        self.assertEqual(audit_receipts(self.root)["verified_traders"],1)
        snapshot["balances"][receipt["from"]][1] -= 1
        (folder/"chain-snapshot.json").write_text(json.dumps(snapshot))
        with self.assertRaisesRegex(ValueError,"balances disagree"):
            audit_receipts(self.root)

    def test_signed_vote_mapping_to_keyper_trace(self):
        directory = self.root
        addresses = ["0x" + f"{i:040x}" for i in range(1,4)]
        ready = {"pinned_contracts":{"providers":dict(enumerate(addresses))}}
        (directory/"ready.json").write_text(json.dumps(ready))
        tx, digest, signature = "0x"+"1"*64, "0x"+"2"*64, "0x"+"3"*130
        batches = {"bid1":{"target_block":12,"tx_hashes":[tx]}}
        votes = {p:dict(digest=digest,signature=signature) for p in addresses}
        events = [dict(kind="batch_evidence",batch_id="bid1",keyper="keyper-1",bid_scope="scope",signed_votes=votes)]
        records = [dict(source="keyper-1",fields=["OPEN_LOOP","vote","23","12","scope",p,digest,signature,tx])
                   for p in addresses]
        trace = directory/"protocol-trace.jsonl"
        trace.write_text("".join(json.dumps(r)+"\n" for r in records))
        self.assertEqual(audit_native_votes(directory,events,batches,{"bid1"}),1)
        records[0]["fields"][4] = "different-scope"
        trace.write_text("".join(json.dumps(r)+"\n" for r in records))
        with self.assertRaisesRegex(ValueError,"differs from keyper"):
            audit_native_votes(directory,events,batches,{"bid1"})

    def test_aggregate_and_figures(self):
        self.fixture([event(7,"end",run_status="complete")])
        out = self.root.parent/"aggregate"
        result = aggregate(self.root.parent,out)
        self.assertEqual(result["valid_runs"],1)
        for name in ("throughput","mean_wait_s","mean_batch_size","backlog"):
            ElementTree.parse(out/(name+".svg"))
        for name in ("runs","summary","proportional"):
            self.assertTrue((out/(name+".csv")).exists())

    def test_failed_and_early_end(self):
        self.fixture([event(5,"end",run_status="complete")])
        self.assertFalse(analyze_run(self.root)["valid"])
        self.fixture([event(7,"end",run_status="failed")])
        self.assertFalse(analyze_run(self.root)["valid"])


if __name__ == "__main__":
    unittest.main()
