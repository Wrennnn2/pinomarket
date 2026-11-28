# Performance Evaluation 证据索引

从[完整数据表](PERFORMANCE_DATA.csv)选择协议、批量上限、来单速率和登记窗口，再按下表找到对应记录。Open-loop 基线包含 30 个配置和 31 次尝试。Direct 的 B=8、λ=0.80 在 `attempt-001` 中断，未取得最终链快照，`attempt-002` 是该配置的有效样本。两组 W=8 补测另计，其 W=16 对照已包含在 30 组中。[基线逐次清单](../../../runs/open-loop/final-summary/runs.csv) · [矩阵完整性](../../../runs/open-loop/final-summary/matrix-status.json)

数据表中，`rate` 和 `throughput` 的单位分别为到达单/秒和成交单/秒，`*_fraction` 使用 0–1，`*_wait_s` 使用秒。`experiment_type` 区分 30 个基线与 2 个 W=8 补测，`registration_window_blocks` 仅适用于共同登记。

## 可随仓库独立核查的材料

| 核查问题 | 文件 | 读法 |
|---|---|---|
| 30 组基线的指标、批量与积压 | [逐配置汇总](../../../runs/open-loop/final-summary/summary.csv)、[基线报告](../../../runs/open-loop/final-summary/REPORT.zh-CN.md)、[逐秒积压图](../../../runs/open-loop/final-summary/backlog.svg) | 配置键为 `mode, batch, rate`。尝试清单的 `run` 指向具体采集目录。 |
| 32 个有效配置及中断尝试的逐单证据 | [原始导出表及回执审计摘要 ZIP](EVIDENCE/open-loop-records.zip) | 内部按 `matrix/<配置>/attempt-*/` 和 `registration-window8/results/<配置>/attempt-*/` 分层。每个有效尝试有 `trace.csv`、`orders.csv`、`batches.csv`、`backlog.csv` 和 `receipt-audit.json`。中断尝试保留前四份导出，缺少回执审计。 |
| 登记拒绝、节点额度、开轮周期 | ZIP 根目录的 `rejection-breakdown.csv`、[基线逐轮高度及时间界](../../../runs/open-loop/final-summary/registered-round-heights.csv)、[入口逐轮观测](../../../runs/open-loop/final-summary/registered-round-observations.csv) | 拒单表按 `run, order_id` 连接逐单表，仅含测量期到达的最终拒单。基线 895 条、补测 189 条。按五个 `promises_node_*` 列数节点承诺，用 `unique_accepted_orders` 数唯一订单。首单至末单的观测跨度、开放时间界、关窗至重开时间界各有单独字段。 |
| 改变登记窗口后的得失 | [配对结果](../../../runs/open-loop/registration-window8/paired-results.csv)、[逐轮统计](../../../runs/open-loop/registration-window8/paired-rounds.csv)、[补测说明](../../../runs/open-loop/registration-window8/RESULTS.zh-CN.md)、[离线分类与轮次计算](../../../runs/open-loop/registration-window8/compare.py) | 固定 B=8，分别在 λ=0.30 和 1.60 对照 W=8 与 16。用 `window_swaps`、`cohort_swaps`、`planned` 复核吞吐及完成率。周期上下界来自轮次观测。 |
| Direct 的锁批、成交间隔与瓶颈 | ZIP 中 Direct 的 `orders.csv`、`batches.csv`、`backlog.csv`，[锁批与中继观测实现](../../../scripts/open_loop/pinomarket.py) | 可计算 `batch − planned_s` 与 `swapped − batch`、相邻锁批时间差及任一秒待处理量。`decrypted` 记录主机观察到已提交的服务结果。逐单证书传播、共识轮次以及 EVM 内部服务耗时没有独立起止时间。 |
| Shutter 对照的目标块、顺序和实际落块 | [按配置与阶段汇总](../../../runs/open-loop/shutter-fulfillment-audit/by-config.csv)、[逐 bid](../../../runs/open-loop/shutter-fulfillment-audit/bids.csv)、[逐交易](../../../runs/open-loop/shutter-fulfillment-audit/orders.csv)、[判据与结论](../../../runs/open-loop/shutter-fulfillment-audit/AUDIT.zh-CN.md) | 逐 bid 表筛 `phase=measurement` 得 180 行。按 `target_ok, order_ok` 对通过、仅错块、仅错序、两者均错计数得 132、46、1、1。全程对应 185、58、3、1。按 bid 的履约分母与按订单的成交分母不同。 |
| 签名与本地转发偏差 | [验签计数与数据库指纹](../../../runs/open-loop/shutter-fulfillment-audit/verification/signature-verification.json)、[验签程序](../../../runs/open-loop/shutter-fulfillment-audit/verification/verify.go)、[复核输入](../../../runs/open-loop/shutter-fulfillment-audit/verification/README.zh-CN.md)、[逐 bid 时序](../../../runs/open-loop/shutter-fulfillment-audit/timing-bids.csv)、[逐交易时序](../../../runs/open-loop/shutter-fulfillment-audit/timing-orders.csv)、[日志对齐程序](../../../runs/open-loop/shutter-fulfillment-audit/timing-audit.py) | 247 个 bid 共 741 份不同 provider 承诺通过归档验签。比较 `signed_order_candidate_ids, rpc_call_order_ids, evm_order_ids` 可定位 4 次中继重排。在时序表用 `missed` 筛晚到订单，再比较最早完整密钥发送、发交易 RPC 方法日志与目标块发布的时差。逐笔入池和矿工选单时刻未知。 |
| 历史 Closed-loop 满批结果 | [方法及未完成尝试](../full-batch/method.md)、[27 次完成运行的批次与成交记录](../full-batch/verified-runs.json)、[按 B 汇总](../full-batch/curves.csv) | JSON 中有 27 个运行对象、126 个 `waves` 和 864 单。每次发一整批并等全部成交，再开始下一批。按单次 `orders / elapsed_s` 复算吞吐，再按配置汇总三个重复。 |

## 只读复算示例

从材料包目录运行以下代码，只读取 ZIP。以 Direct、B=4、λ=1.60 为例，测量窗内成交 200 单，测量期计划到达 288 单，其中 288 单在截止前成交。对应 EVM 吞吐 1.111 单/秒、成交平均延迟 42.035 秒、P95 为 101.212 秒。将配置名换成另一组即可核对该组记录，注意 B=8、λ=0.80 的有效 Direct 运行编号。

```python
import csv
import io
from statistics import mean, quantiles
from zipfile import ZipFile

with ZipFile("EVIDENCE/open-loop-records.zip") as archive:
    path = "matrix/direct-B4-load1.60/attempt-001/orders.csv"
    with archive.open(path) as data:
        rows = list(csv.DictReader(io.TextIOWrapper(data, encoding="utf-8")))

window_swaps = sum(60 <= float(row["swapped"]) < 240 for row in rows if row["swapped"])
cohort = [row for row in rows if row["measurement_arrival"] == "1"]
waits = [float(row["wait_s"]) for row in cohort if row["outcome"] == "swapped"]
print(window_swaps / 180, len(waits) / len(cohort),
      mean(waits), quantiles(waits, n=100, method="inclusive")[94])
```

使用 `batches.csv` 时，按批次观测时刻 `60 ≤ t < 240` 选择非空批次，再用 `size` 计算实际批量及满批率。使用 `trace.csv` 时，可对同一速率各文件的原始字节求 SHA-256，和逐次清单的 `trace_sha256` 比较。排空成交取全部订单中 `240 ≤ swapped ≤ observation_end_s` 的记录，其中 `observation_end_s` 见逐次运行清单。

## 完整实验机归档

下列路径从仓库根目录计算。完整的事件流、RPC 回执和进程日志在实验机留存。ZIP 收录逐单导出和回执审计结果；从原始收据、日志或 bidder 数据库重做底层核验，需要相应的本机归档。

| 位置 | 可复核内容 |
|---|---|
| `runs/open-loop/matrix/<配置>/<尝试>/` 和 `runs/open-loop/registration-window8/results/<配置>/<尝试>/` | 配置名示例为 `direct-B4-load1.60`、`registered-B8-load0.30`、`shutter-B16-load0.80`。`config.json` 记载参数和轨迹指纹，`environment.json` 记载主机、工具与源码指纹，`events.jsonl` 是主机时间事件流，`metrics.json` 记录观测截止和有效性。中断记录在 `matrix/direct-B8-load0.80/attempt-001/interruption.json`，路径前缀为 `runs/open-loop/`。 |
| 各 Pinomarket 尝试的 `pinomarket/` | `manifest.json` 的 `policy` 含节点、门槛、窗口与额度配置。`submissions/<订单号>-ack.json`、`*-packet.json` 与事件流互证入站经过；对拒单应结合 `events.jsonl` 的原始错误详情。`node-{0..4}.log`、`relay.log`、`receipts/<批号>.json` 及 `chain-snapshot.json` 可复核节点、锁批和市场事件。 |
| 各 Shutter 尝试的 `native/` | `orders.json` 映射交易，`protocol-trace.jsonl` 记录协议事件，`receipts/<交易哈希>.json`、`chain-snapshot.json` 和 `inclusion-checks.json` 可复核成交与位置。`ready.json` 保存就绪拓扑和 `private_log_directory_name`。 |
| `runs/primev-native/run-logs/<private_log_directory_name>/`、`runs/primev-native-env/anvil-31337.log` | 按 `ready.json` 精确匹配本轮 sequencer、三个 Keyper、provider 日志。时序表的文件名、行号和块哈希可回溯至这些日志。 |
| `runs/primev-native-env/primev-data/bidder/` | 包含原始 preconfirmation 与私有材料。应从停止写入的本地副本运行验签。公开指纹和已完成的核验计数可用于识别同一归档。 |

## 方法、实现与协议测试

- [实验定义](../../../docs/OPEN_LOOP_EXPERIMENT.zh-CN.md)、[实验驱动说明](../../../scripts/open_loop/README.zh-CN.md)、[环境与工具](../../../scripts/open_loop/SETUP.zh-CN.md)及[统一驱动](../../../scripts/open_loop/run.py)定义到达时刻、32 个客户端工作线程和计时边界。检查 `trace`、`execution_chain` 和 `measure`。
- [Pinomarket 客户端](../../../scripts/open_loop/pinomarket.py)、[Shutter 客户端与本地 relay](../../../scripts/open_loop/native.py)、[3 份 Keyper 解密门槛部署](../../../scripts/primev-native/DeployShutter.s.sol)及[三份 provider 承诺门槛](../../../scripts/primev-native/README.zh-CN.md)说明各路径的签名、出批与成交观测条件。
- [离线分析器](../../../scripts/open_loop/analyze.py)的 `_analyze`、`quantile` 与 `aggregate` 分别给出统计口径、线性插值分位数与组间汇总。[回执审计](../../../scripts/open_loop/receipts.py)的 `audit_receipts` 对照市场合约事件、交易身份、输出金额、储备和余额；[现有分析器测试](../../../scripts/open_loop/test_analyze.py)包含时间窗与迟到成交用例。
- [登记状态机](../../../internal/live/state.go)、[节点额度检查](../../../internal/live/node.go)和[补测启动器](../../../runs/open-loop/registration-window8/reproduce.py)可核对额度计算、提案服务规则及 W=8 的唯一参数变更。[协议说明](../../../docs/LIVE_PROTOCOL.zh-CN.md)、[收录和跨轮队列测试](../../../internal/live/state_test.go)中的 `TestLiveStateQuorumIntersectionInclusionAndOmissionEvidence`、`TestLiveStateQueueReservationAndServiceAcrossRounds`、`TestLiveRegistrationIncludesEveryConfirmedList` 以及[封印遗漏/篡改测试](../../../internal/live/protected_ingress_test.go)给出保护机制及其适用条件。性能表记录的是所测负载下的表现。
