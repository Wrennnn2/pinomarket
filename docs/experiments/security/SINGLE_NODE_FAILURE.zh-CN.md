# Pinomarket 单节点退出实验

**3/3 PASS** · 2026-11-29

在三次独立运行中，两笔加密订单各取得五份有效 Admission Promise 后，`node-5` 在 CometBFT 高度 2 退出。其余四个 Validator 在高度 30 完成锁序，在高度 32 完成订单揭示，随后签署 EVM 批次。三轮 Anvil 均在区块 2 成功执行两个 Swap。核验至区块 3，未发现遗漏、顺序错误或重复成交。

## 三轮汇总

时刻为 2026-11-29 香港时间 HKT。退出时刻取驱动回收子进程并确认退出码的时间，耗时为每轮从启动至核验及清理完成的单调时钟读数。

| Trial | 退出节点及故障时机 | 后续共识提交 | 解密份额 | EVM 签名 | EVM 交易哈希 | 审计结果 | 运行耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `trial-01` | `node-5`，PID 16858，09:00:29.998177，受理后、锁序前，高度 2 | 高度 4–33，连续 30 个，每块 4 签名 | 每单 4 份 | 4 个不同存活成员 | `0xad27921f03992ffa81328adb7797350e64300936d91f419b03b0e2318719f766` | PASS，9/9 | 48.655483 秒 |
| `trial-02` | `node-5`，PID 18009，09:06:44.620984，受理后、锁序前，高度 2 | 高度 4–33，连续 30 个，每块 4 签名 | 每单 4 份 | 4 个不同存活成员 | `0x41e27ce03667ae30a6c9b2a6ead35bf2593157bf821524fac4e799c9a7401cab` | PASS，9/9 | 44.536435 秒 |
| `trial-03` | `node-5`，PID 18158，09:07:42.333852，受理后、锁序前，高度 2 | 高度 4–33，连续 30 个，每块 4 签名 | 每单 4 份 | 4 个不同存活成员 | `0xc06cb4a0e82452f3ef88f4042b5398b3399af6fd62cac5e1a4d14942ac997f71` | PASS，9/9 | 44.790675 秒 |

每个 `PASS` 均基于本轮归档的状态机重放、签名核验、原始 Anvil 回执和链上对账。原先保留的 `trial-01` 与两轮新增尝试均通过，三轮各 98 项归档摘要已校验。 [三轮复核汇总](../../../runs/security/node-failure/three-trial-verification.json)

## 配置与隔离

| 参数 | 三轮配置 |
| --- | --- |
| Worktree | `/Users/elena/Documents/ChatGPT/pinomarket-node-failure` |
| 分支与基线 | `exp/single-node-failure` · `8b9a332b4057e5b1919dafcecac1eb7aa873ccc4` |
| Validator | 5 个独立等权进程，故障数 `f=1`，共识法定人数 `q=4`，解密门限 `t=3`，EVM 签名门限 4 |
| 当前协议参数 | Common Registration，`identity` 排序，登记窗口 24 块，配置提交间隔 500 ms，队列容量 30、服务批次容量 2 |
| 工具 | macOS ARM64，Python 3.9.6，Go 1.23.12，CometBFT v0.38.26，Anvil/Cast/Forge 1.7.1，solc 0.8.24 |
| EVM | 独立 loopback Anvil，chain ID 31337，手动挖块，分别在端口 31061、40187、33838 启动 |

每轮独立初始化市场和五个 Validator，在不同目录生成 CometBFT home、数据库、密钥和两笔新的加密订单。三轮的网络会话、端口、进程、订单 ID、锁 ID、部署交易、结算交易及结算块哈希各不相同。三套链使用相同的默认 Anvil 部署者，其首笔部署均生成合约地址 `0x5fbdb2315678afecb367f032d93f642f64180aa3`。每轮均从区块 1 的新部署开始，并独立检查初始余额及 nonce。 [工具链与构建记录](../../../runs/security/node-failure/toolchain/PROVENANCE.md)

## 故障注入与九项验收

每轮客户端依次提交 `carol:0` 买入 70,000 和 `alice:0` 买入 100,000，最小输出量均为 1。驱动先验证两份完整的客户端受理回执，再向本轮 `node-5` 子进程发送 SIGKILL，等到 `wait()` 返回 `-9` 后记录四个存活节点的状态。此时每轮均还在高度 2，登记窗口到高度 26 才关闭，队列为空，尚无已登记或已锁订单。末尾复查确认该节点的应用、Comet RPC 和 P2P 端口仍均拒绝连接。每轮结束后核对本轮 16 个端口均已关闭。

| # | 验收项 | 三轮核验结果 |
| --- | --- | --- |
| 1 | 五节点启动 | 每轮都有五个不同 PID，应用健康且各有提交高度。 |
| 2 | 加密订单受理 | Carol、Alice 每单均取得五个不同成员的有效 Admission Promise，早于 SIGKILL。 |
| 3 | 锁序前真实退出 | PID 回收、退出码、端口检查及退出后的高度 2 状态一致。离线重放认证这些状态，最终锁在高度 30。 |
| 4 | 故障后共识进展 | 核验高度 4–33 共 30 个连续提交，每块四份有效 precommit 全来自 `node-1` 至 `node-4`，签名时间均晚于退出确认。核验起点留出可能在退出时已进行的高度 3。 |
| 5 | 正确登记和锁序 | 高度 29 的 Common Registration 选中四个存活节点的名单。高度 30 的锁恰含预期两单，顺序为 `alice:0 → carol:0`。 |
| 6 | 门限解密 | 高度 31 每单提交四份通过配对验证、成员索引不同的解密份额，高度 32 重放揭示两单，达到门限 3。 |
| 7 | EVM 批次签名 | 四份有效签名恢复到 `node-1` 至 `node-4` 的四个登记地址，绑定同一锁、合约和有序订单。链上 `batchDigest`、Go 证书及 Cast 编码与执行交易一致。 |
| 8 | 真实 EVM 成交 | 每轮原始回执的 `status=0x1`，同一锁的两个 `Swapped` 后跟一条 `BatchExecuted`。事件中的交易者、输入量和顺序与锁及揭示一致。 |
| 9 | 对账、去重及独立审计 | 末态储备、钱包余额、nonce 和市场日志逐项正确。`AuditNetwork` 与独立离线验证均通过，复跑输出与归档相同。 |

离线核验以每轮公开 manifest 为信任根，验证 CometBFT 签名和块链接，并重放状态机。高度 33 的签名头绑定高度 32 的应用哈希。CometBFT 要求同一块的提交票权严格超过三分之二，五个等权成员需要四票。 [CometBFT v0.38.26 共识规范](https://github.com/cometbft/cometbft/blob/v0.38.26/spec/consensus/consensus.md)

## Anvil 成交与对账

CometBFT 中的 `awaiting_evm` 表示协议已揭示订单并可交给执行。链上成交另由 Anvil 区块 2 的原始交易、回执、事件及合约状态逐项确认。三轮各有一笔 `executeBatch`，消耗 gas 分别为 211,190、211,158、211,170。独立复核解码实际 calldata 和日志，并按 `floor(reserveAsset × amountIn / (reserveQuote + amountIn))` 逐笔复算输出。

| 成交顺序 | 订单 | 支出 quote | 获得 asset | 最终 quote | 最终 asset | 最终 nextNonce |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | `alice:0` | 100,000 | 90,909 | 900,000 | 90,909 | 1 |
| 2 | `carol:0` | 70,000 | 54,390 | 930,000 | 54,390 | 1 |

三轮的 Bob 和 seller 各维持 1,000,000 quote、0 asset、nonce 0。池储备从 1,000,000 / 1,000,000 更新为 1,170,000 quote / 854,701 asset。每轮从部署到区块 3 的市场日志恰为两条 `Swapped` 和一条 `BatchExecuted(1, lockId)`，`nextBatch=2` 且 `executedLock=true`。

## 适用范围与重试

- **Crash Fault 与 Byzantine Fault。** 本实验注入的是 crash-stop，故障进程退出后保持离线。Byzantine Fault 允许故障节点任意偏离协议，例如向不同节点发送矛盾消息。本轮结论限于前者。 [Lamport、Shostak 与 Pease，1982](https://www.microsoft.com/en-us/research/publication/byzantine-generals-problem/)
- **实际进展与一般 Liveness。** 三轮均观察到同机 loopback、固定节点、受理后至登记前这一个故障时点的端到端进展。一般活性保证还要明确网络时序、故障模型与协议前提；三轮记录属于这组条件下的实验证据。时间顺序由同机进程记录与签名时间戳相互印证。 [Dwork、Lynch 与 Stockmeyer，1988](https://groups.csail.mit.edu/tds/papers/Lynch/jacm88.pdf)
- **失败及重试。** 两个新增 trial 均首次通过，首轮原始记录完整保留。最初准备工具链时的 TLS 与下载超时，以及 Go 1.23 默认用户遥测目录时间戳更新，详见构建记录。复现构建使用 worktree 内的 `TEST_TELEMETRY_DIR`。本次复核将 Go 的可变精度时间戳标准化后交给 Python 3.9 解析。 [工具链记录](../../../runs/security/node-failure/toolchain/PROVENANCE.md)

## 本地证据

下列索引指向指定 worktree 内的原始归档。每轮还保留 `timeline.jsonl`、`ports.json`、`run-config.json`、两个受理回执、前后状态快照、逐块 CometBFT 原始响应及完整进程日志。原始运行数据由 Git 忽略，私有配置、开发密钥及包含助记词的 Anvil 启动日志留在本地。

| Trial | 完整目录 | 故障、共识与离线核验 | EVM 核验 | 完整性 |
| --- | --- | --- | --- | --- |
| 01 | [trial-01](../../../runs/security/node-failure/trial-01/) | [退出记录](../../../runs/security/node-failure/trial-01/fault.json) · [离线核验](../../../runs/security/node-failure/trial-01/offline-verification.json) | [原始回执](../../../runs/security/node-failure/trial-01/settlement-receipt.json) · [对账](../../../runs/security/node-failure/trial-01/evm-verification.json) | [SHA256SUMS](../../../runs/security/node-failure/trial-01/SHA256SUMS) |
| 02 | [trial-02](../../../runs/security/node-failure/trial-02/) | [退出记录](../../../runs/security/node-failure/trial-02/fault.json) · [离线核验](../../../runs/security/node-failure/trial-02/offline-verification.json) | [原始回执](../../../runs/security/node-failure/trial-02/settlement-receipt.json) · [对账](../../../runs/security/node-failure/trial-02/evm-verification.json) | [SHA256SUMS](../../../runs/security/node-failure/trial-02/SHA256SUMS) |
| 03 | [trial-03](../../../runs/security/node-failure/trial-03/) | [退出记录](../../../runs/security/node-failure/trial-03/fault.json) · [离线核验](../../../runs/security/node-failure/trial-03/offline-verification.json) | [原始回执](../../../runs/security/node-failure/trial-03/settlement-receipt.json) · [对账](../../../runs/security/node-failure/trial-03/evm-verification.json) | [SHA256SUMS](../../../runs/security/node-failure/trial-03/SHA256SUMS) |

## 复现

从指定 worktree 根目录运行以下命令。全新环境的下载、校验和隔离构建命令见 [工具链记录](../../../runs/security/node-failure/toolchain/PROVENANCE.md)。

```bash
cd /Users/elena/Documents/ChatGPT/pinomarket-node-failure
TOOLCHAIN="$PWD/runs/security/node-failure/toolchain"
export PATH="$TOOLCHAIN/foundry:$PATH"
export XDG_CACHE_HOME="$TOOLCHAIN/xdg-cache"
export XDG_CONFIG_HOME="$TOOLCHAIN/xdg-config"
export XDG_DATA_HOME="$TOOLCHAIN/xdg-data"
RUN_DIR="$PWD/runs/security/node-failure/repro-$(date -u +%Y%m%dT%H%M%SZ)"
python3 scripts/security/run-single-node-failure.py \
  --run-dir "$RUN_DIR" \
  --pinocchio "$TOOLCHAIN/pinocchio" \
  --verifier "$TOOLCHAIN/node-failure-verify" \
  --artifact "$TOOLCHAIN/contracts/Market.sol/BatchMarket.json"
```

离线复核三轮的共识、解密、EVM 证书和归档完整性。成交及余额的原始 EVM 证据可从上表各轮目录读取。

```bash
set -e
BASE="$PWD/runs/security/node-failure"
for trial in trial-01 trial-02 trial-03; do
  "$BASE/toolchain/node-failure-verify" -run-dir "$BASE/$trial"
  (cd "$BASE/$trial" && shasum -a 256 -c SHA256SUMS)
done
```
