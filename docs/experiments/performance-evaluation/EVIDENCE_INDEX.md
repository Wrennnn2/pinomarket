# Performance Evaluation 证据索引

从[完整数据表](PERFORMANCE_DATA.csv)选择 `mode, batch, rate, registration_window_blocks`。主矩阵每个配置有三行，`repeat=1,2,3` 分别是原始基线、Round 2、Round 3。30 个配置共 90 次有效运行。两组 `experiment_type=registration_window8` 各有一行，`n_valid=1`。这些补测与 W=16 的原始基线有历史配对，与三次 W=16 运行的均值比较时，须分别注明样本数。

`rate`、`throughput` 的单位为单/秒，`*_fraction` 使用 0–1，`*_wait_s` 使用秒。每行的 `source_metrics` 是原实验机上指标文件相对于仓库根目录的路径，`archive` 和 `archive_prefix` 是随仓库发布的 ZIP 及其内部目录。紧凑的[逐次指标](PER_RUN_METRICS.csv)用同一组配置键加 `repeat` 定位这 90 次运行。[逐配置统计](PER_CONFIG_STATS.csv)对每项指标报告三次运行的算术均值、样本标准差（分母 n−1）、最小值和最大值。`p95_latency_s_mean` 对三个运行级 P95 取算术均值。

[运行清单](RUN_MANIFEST.csv)包含主矩阵的 100 次尝试。Round 1 有 30 次有效、1 次无效（Direct B=8、λ=0.80 在测量结束前中断，缺少链快照，随后 `attempt-002` 有效）。Round 2 有 30 次有效、8 次无效，其中 7 次在启动时找不到 Anvil 可执行文件，另 1 次因三项预检共用启动器时限而中断 Shutter 预检。Round 3 有 30 次有效、1 次同类预检超时。9 次新增无效尝试均保留其目录与原因。公开清单中的 `start_utc` 是运行开始时间，`observation_end_s` 是观测截止相对时刻。归档文件修改时间会受后续导出影响，因此清单不以它推算单次运行耗时。W=8 两组有效补测另见[完整数据表](PERFORMANCE_DATA.csv)。

## 可随仓库独立核查的材料

| 核查问题 | 文件 | 读法 |
|---|---|---|
| 90 次主矩阵运行的指标、批量、积压与代码版本 | [逐次指标](PER_RUN_METRICS.csv)、[逐配置统计](PER_CONFIG_STATS.csv)、[运行清单](RUN_MANIFEST.csv) | `valid_run_paths` 列出每个配置的三份原始记录。`base_commit` 和 `source_sha256` 记录运行版本。测量窗积压均值与峰值取逐秒 `backlog.csv` 中 60 ≤ t ≤ 240 的 total。 |
| 逐单、逐批、积压和回执审计 | [证据路径对照表](EVIDENCE_INDEX.csv)、[基线及补测 ZIP](EVIDENCE/open-loop-records.zip)、[重复运行 ZIP](EVIDENCE/repeat-open-loop-records.zip) | 对照表给出主矩阵 100 次尝试和两次 W=8 补测的本机相对路径及 ZIP 位置。每份有效记录包含 `trace.csv`、`orders.csv`、`batches.csv`、`backlog.csv` 和 `receipt-audit.json`。无效尝试只收录已产生的导出。 |
| 相同负载是否使用相同订单编号与计划到达轨迹 | [轨迹哈希核验](TRACE_VALIDATION.csv) | 对各 ZIP 内原始 `trace.csv` 字节求 SHA-256，和运行清单比对。λ=0.30、0.40、0.80、1.60 分别覆盖 27、9、27、27 次有效运行，每个速率仅一个文件指纹。 |
| 登记拒单原因与开轮周期 | [逐单拒因](EVIDENCE/registration-rejections.csv)、[逐轮时间界与受理量](EVIDENCE/registration-rounds.csv)、[分类与时间界算法](../../../runs/open-loop/registration-window8/compare.py)、[原始基线节点观测](../../../runs/open-loop/final-summary/registered-round-observations.csv) | 拒因表按 `run_path,order_id` 连接逐单表，对测量期到达、最终拒绝的订单分类。W=16 三轮共 2,688 条，W=8 共 189 条。`event_reason` 是驱动粗分类，`reason` 是结合原始事件细节的原因。`PER_CONFIG_STATS.csv` 的 `rejection_reason_counts` 为原始汇总中的**全程粗分类**，分母与此表不同。逐轮表对 `complete_measurement_cycle=1` 提供可计算的完整周期开轮时间界，`unique_admitted` 数唯一订单。 |
| 改变登记窗口后的得失 | [主矩阵与 W=8 逐次数据](PERFORMANCE_DATA.csv)、[W=16 三次统计](PER_CONFIG_STATS.csv)、[原始配对结果](../../../runs/open-loop/registration-window8/paired-results.csv)、[原始补测说明](../../../runs/open-loop/registration-window8/RESULTS.zh-CN.md) | 固定 B=8，分别在 λ=0.30 和 1.60 比较。原始配对表的每侧都是一次运行。主报告中 W=16 为三次均值，W=8 仍为一次观测。 |
| Direct 锁批、成交间隔与瓶颈 | 两份 ZIP 中各次 Direct 的 `orders.csv`、`batches.csv`、`backlog.csv`，[锁批与中继观测实现](../../../scripts/open_loop/pinomarket.py) | 计算 `batch − planned_s`、`swapped − batch`、相邻锁批时间差及逐秒积压；`decrypted` 是主机观察已提交服务结果的时刻。证书传播和共识内部缺少独立起止观测。 |
| Shutter 三份 provider 承诺及本地交付 | [逐次履约汇总](SHUTTER_FULFILLMENT.csv)、[逐 bid 与实际 EVM 位置](EVIDENCE/shutter-bids.csv)、[逐份签名及摘要](EVIDENCE/shutter-signed-votes.csv) | 用 `run_path,bid_id` 连接。759 个 bid 的 2,277 份摘要签名均经 secp256k1 验证并恢复到对应 provider 地址，运行时审计也将这三份签名与 Keyper 记录逐项核对。逐 bid 表按承诺顺序列出交易哈希及每笔实际 (block, tx_index)。检查同一目标块、以及按位置排序后是否保持原顺序。`phase=measurement` 时三轮各 180 个 bid，共 540 个。 |
| 历史基线的完整验签及中继时序 | [原始 payload 离线验签](../../../runs/open-loop/shutter-fulfillment-audit/verification/signature-verification.json)、[验签代码与输入](../../../runs/open-loop/shutter-fulfillment-audit/verification/README.zh-CN.md)、[逐 bid 时序](../../../runs/open-loop/shutter-fulfillment-audit/timing-bids.csv)、[逐交易时序](../../../runs/open-loop/shutter-fulfillment-audit/timing-orders.csv)、[判据与限制](../../../runs/open-loop/shutter-fulfillment-audit/AUDIT.zh-CN.md) | 从 bidder 原始 payload 重算域、目标块及顺序的离线核验覆盖基线 247 个 bid、741 份承诺。基线 4 次重排的 relay 调用顺序诊断限于该轮。重复轮次的公开签名核验使用归档摘要，目标块及顺序使用原生 bid 记录，与实际成交位置比较。 |
| 历史 Closed-loop 满批结果 | [方法及未完成尝试](../full-batch/method.md)、[27 次完成运行](../full-batch/verified-runs.json)、[按 B 汇总](../full-batch/curves.csv) | 每批等全部成交才发下一批，27 次运行、126 个 waves、864 单。该组采用独立提交与计时口径。 |

## 只读复算示例

从材料包目录运行以下示例。代码按 `archive_prefix` 定位 Direct B=4、λ=1.60 的三份证据，对每次运行分别计算测量窗吞吐量、含排空完成率、成功订单平均延迟和 P95，再报告运行间均值和样本标准差。

```python
import csv
import io
from statistics import mean, quantiles, stdev
from zipfile import ZipFile

with open("PERFORMANCE_DATA.csv", newline="") as f:
    runs = [r for r in csv.DictReader(f) if r["mode"] == "direct"
            and int(r["batch"]) == 4 and float(r["rate"]) == 1.60]
measures = []
for run in runs:
    with ZipFile(run["archive"]) as z, z.open(run["archive_prefix"] + "/orders.csv") as f:
        orders = list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")))
    window = sum(60 <= float(o["swapped"]) < 240 for o in orders if o["swapped"])
    cohort = [o for o in orders if o["measurement_arrival"] == "1"]
    waits = [float(o["wait_s"]) for o in cohort if o["outcome"] == "swapped"]
    measures.append((window / 180, len(waits) / len(cohort), mean(waits),
                     quantiles(waits, n=100, method="inclusive")[94]))
for label, values in zip(("orders/s", "completed", "latency_s", "p95_s"), zip(*measures)):
    print(label, mean(values), stdev(values), min(values), max(values))
```

使用 `batches.csv` 时按批次观测时刻 60 ≤ t < 240 选择非空批次，再用 `size` 计算实际批量及满批率。排空成交取全部订单中 240 ≤ swapped ≤ observation_end_s 的记录。历史基线 ZIP 内 `matrix/` 和 `registration-window8/results/` 为内部路径前缀，重复实验 ZIP 内为 `round-2/` 和 `round-3/`。

## 完整实验机归档

下列路径从仓库根目录计算。完整的事件流、RPC 回执和进程日志在实验机留存。两份 ZIP 收录逐单导出和回执审计结果；从原始收据、日志或 bidder 数据库重做底层核验，需要相应的本机归档。

| 位置 | 可复核内容 |
|---|---|
| `runs/open-loop/matrix/<配置>/<尝试>/`、`runs/open-loop/repeat-study-2026-11-29/round-{2,3}/<配置>/<尝试>/` 及 `runs/open-loop/registration-window8/results/<配置>/<尝试>/` | 配置名示例为 `direct-B4-load1.60`、`registered-B8-load0.30`、`shutter-B16-load0.80`。`config.json` 记载参数和轨迹指纹，`environment.json` 记载主机、工具与源码指纹，`events.jsonl` 是主机时间事件流，`metrics.json` 记录观测截止和有效性。中断记录在 `matrix/direct-B8-load0.80/attempt-001/interruption.json`，路径前缀为 `runs/open-loop/`。 |
| `runs/open-loop/repeat-study-2026-11-29/` | 来源归档的 `RUN_MANIFEST.csv`、`PER_RUN_METRICS.csv`、`PER_CONFIG_STATS.csv`、`TRACE_VALIDATION.csv` 和 `SHUTTER_FULFILLMENT.csv` 可与公开表对照。启动顺序、超时和检查点记录在 `driver.log`、`run-list.jsonl` 和 `checkpoint.json` 中。 |
| 各 Pinomarket 尝试的 `pinomarket/` | `manifest.json` 的 `policy` 含节点、门槛、窗口与额度配置。`submissions/<订单号>-ack.json`、`*-packet.json` 与事件流互证入站经过；对拒单应结合 `events.jsonl` 的原始错误详情。`node-{0..4}.log`、`relay.log`、`receipts/<批号>.json` 及 `chain-snapshot.json` 可复核节点、锁批和市场事件。 |
| 各 Shutter 尝试的 `native/` | `orders.json` 映射交易，`protocol-trace.jsonl` 记录协议事件，`receipts/<交易哈希>.json`、`chain-snapshot.json` 和 `inclusion-checks.json` 可复核成交与位置。`ready.json` 保存就绪拓扑和 `private_log_directory_name`。 |
| `runs/primev-native/run-logs/<private_log_directory_name>/`、`runs/primev-native-env/anvil-31337.log` | 按 `ready.json` 精确匹配本轮 sequencer、三个 Keyper、provider 日志。时序表的文件名、行号和块哈希可回溯至这些日志。 |
| `runs/primev-native-env/primev-data/bidder/` | 包含原始 preconfirmation 与私有材料。应从停止写入的本地副本运行验签。公开指纹和已完成的核验计数可用于识别同一归档。 |

## 方法、实现与协议测试

- [实验定义](../../../docs/OPEN_LOOP_EXPERIMENT.zh-CN.md)、[实验驱动说明](../../../scripts/open_loop/README.zh-CN.md)、[环境与工具](../../../scripts/open_loop/SETUP.zh-CN.md)及[统一驱动](../../../scripts/open_loop/run.py)定义到达时刻、32 个客户端工作线程和计时边界。检查 `trace`、`execution_chain` 和 `measure`。
- [Pinomarket 客户端](../../../scripts/open_loop/pinomarket.py)、[Shutter 客户端与本地 relay](../../../scripts/open_loop/native.py)、[3 份 Keyper 解密门槛部署](../../../scripts/primev-native/DeployShutter.s.sol)及[三份 provider 承诺门槛](../../../scripts/primev-native/README.zh-CN.md)说明各路径的签名、出批与成交观测条件。
- [离线分析器](../../../scripts/open_loop/analyze.py)的 `_analyze`、`quantile` 与 `aggregate` 分别给出统计口径、线性插值分位数与组间汇总。[回执审计](../../../scripts/open_loop/receipts.py)的 `audit_receipts` 对照市场合约事件、交易身份、输出金额、储备和余额；[现有分析器测试](../../../scripts/open_loop/test_analyze.py)包含时间窗与迟到成交用例。
- [登记状态机](../../../internal/live/state.go)、[节点额度检查](../../../internal/live/node.go)和[补测启动器](../../../runs/open-loop/registration-window8/reproduce.py)可核对额度计算、提案服务规则及 W=8 的唯一参数变更。[协议说明](../../../docs/LIVE_PROTOCOL.zh-CN.md)、[收录和跨轮队列测试](../../../internal/live/state_test.go)中的 `TestLiveStateQuorumIntersectionInclusionAndOmissionEvidence`、`TestLiveStateQueueReservationAndServiceAcrossRounds`、`TestLiveRegistrationIncludesEveryConfirmedList` 以及[封印遗漏/篡改测试](../../../internal/live/protected_ingress_test.go)给出保护机制及其适用条件。性能表记录的是所测负载下的表现。
