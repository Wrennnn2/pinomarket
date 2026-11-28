# 持续来单实验

基线提交为 `dd57f4c9ddb6c3b8e65dbfa0055282eb63d64295`。本次每格只运行一次合格样本。完整矩阵的 30 格包含三个预实验。失败尝试单独保留。历史满批实验的数据不进入统计。

## 复现

需要 Python 3.9+、Go、C 编译器、Foundry、Solidity 0.8.24 和 0.8.26、本机 Shutter + Primev 开发网。原生网络启动、补丁和平台依赖详见 [本机环境](SETUP.zh-CN.md)。从仓库根目录执行以下命令，使用新输出目录。若本机使用本次的工作区内工具，将 `.tools/go/bin` 和 `.tools/foundry-npm` 加入 PATH。

```sh
export NO_PROXY=localhost,127.0.0.1,::1
export no_proxy="$NO_PROXY"
mkdir -p bin
./scripts/go.sh build -o bin/pinocchio ./cmd/pinocchio
forge build --use 0.8.24
python3 scripts/open_loop/run.py --output runs/reproduction --scope matrix
python3 scripts/open_loop/analyze.py --aggregate runs/reproduction
python3 -m unittest discover -s scripts/open_loop -p 'test_*.py'
```

本次本地使用等价的 `forge build --use .tools/foundry-npm/solc-0.8.24`。驱动也接受 ANVIL、FORGE、CAST、PINOCCHIO 四个可执行文件路径。macOS 长时间运行可在 Python 命令前加 `caffeinate -i`。各协议串行使用本机资源，同一次矩阵只启动一个驱动。程序会先对三个模式各执行一次 B=8、λ=0.30，再启动其他配置。诊断失败后重启同一命令会保留失败现场，跳过已通过核验的点。只运行三个预实验可用 `--scope pilots`；指定单个预实验可用 `--scope one --mode direct --batch 8 --rate 0.30`。工程短测需用 `--smoke` 并指定独立输出目录。

## 负载与计时

- 每次使用新市场，相同初始虚拟储备和余额。每单使用独立钱包、nonce 0，买入投入为 100，最低输出为 90。两侧执行链均采用本地 Anvil、chain ID 31337、Cancun、60,000,000 的区块 gas 上限和 1 秒间隔出块。Pinomarket 每次启动新执行链，原生侧复用有 Shutter 合约的执行链并部署新市场。
- 每个速率的相对到达时刻固定为 i/λ，从 i=0 开始。生成器使用有理数。主线程按同一个单调时钟投递到有 32 个工作线程的客户端池，观察线程独立轮询。工作线程开始处理及首次协议 RPC 分别产生 dispatch 与 rpc 事件。既定到达时间和实际调度时间均保留。每个逻辑订单只提交一次。
- 预热区间为 [0,60)，测量区间为 [60,240)。240 秒后停止新增订单，已提交订单继续按正常节奏推进。所有订单有明确终态即可结束排空，最晚观察至 420 秒。结束后读取本地链快照做离线核验，该步骤不占用测量窗口。
- 节点组为 5 个进程，解密门槛 3，委员会签名门槛 4，CometBFT 提交等待 300 ms，窗口 16 个区块。直接组批使用单一固定入口，满批可早提议，到达公开截止高度可提小批。共同登记保留 Aion 证书、容量 40 的共享队列、窗口和节点配额。驱动观察轮状态，及时打开下一轮。
- Shutter 使用带原仓补丁的组件，bid tick 为 10 秒，上限为 B。同一 bid 要由三个不同的已配置 provider 承诺，Keyper 才启动门限揭示。钱包签交易在计时前完成。Pinomarket 的协议消息准备和加密在计时内。Pinomarket 由一笔委员会签名 EVM 批交易执行多单，原生侧按已释放的交易逐笔中继。

## 指标与证据

- 吞吐为测量窗口内观察到的成功 swap 数除以 180 秒，包括在该窗口内成交的预热订单。平均、P50、P95 等待只对测量窗口内到达且在观察截止前实际成交的订单计算，以计划到达为起点，包含客户端排队，分位数使用线性插值。完成率、明确拒单率的分母均为测量期计划到达数。每份数据同时列出受理、拒绝、协议终止、跳过、回滚、受理状态不明及未完成数量。
- 实际批量取测量期观察到的已锁批次（Pinomarket）或已发 bid（Shutter）的订单数。满批比例为其中大小等于 B 的非空批数占比。两者所代表的协议阶段不同。去重成交按逻辑订单 ID。网络超时保留在账本，结合后续注册或执行证据更新状态。
- 逐秒积压由时间戳事件重建，分别为已到达待提交、已提交待确认受理、已受理待终态。共同登记额外采集实际共享队列。原生提交 ACK 代表 sequencer 收到并保存加密交易，直接组批 ACK 代表本地入口受理，共同登记保留节点承诺及共同登记观察。
- 终点为主机观察到可核验 EVM 结果的时刻。不同观察路径的轮询、RPC 与确认开销计入延迟。原生额外导出目标区块、实际区块与顺序核对；本地中继不代表 Ethereum builder 或 oracle 履约结算。
- 每一格的 trace.csv、config.json、environment.json、events.jsonl、orders.csv、batches.csv、backlog.csv、metrics.json 和 receipt-audit.json 位于对应 attempt 目录。节点日志、原始 ACK、交易回执、合约日志及余额快照位于 pinomarket 或 native 子目录。每次原生服务的完整原始日志单独存于 runs/primev-native/run-logs，目录名记录在 native/ready.json。Anvil 启动日志或开发网配置可能含本机测试密钥，仅留在本机。分析脚本可无需运行开发网重新读取归档数据。
- 汇总输出包括逐次 runs.csv、逐配置 summary.csv、相同来单比例的 proportional.csv、矩阵完整性 matrix-status.json 以及 SVG 图表。每格一次只能报告该次运行的观测，不能从重复间差异估计置信区间。
