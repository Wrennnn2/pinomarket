# Open-loop 持续来单实验结果

## 执行状态

- 矩阵要求 30 个配置，本轮 30/30 个配置通过汇总器完整性校验，`complete=true`。
- 共留存 31 个运行尝试：30 个有效结果，以及 1 个失败尝试。失败项是 Direct、B=8、λ=0.80 的 attempt-001，因运行中断、缺失链快照而无效；同一配置的 attempt-002 完整通过校验并计入结果。失败目录和原始记录均保留。
- 每个配置一次；B=8、λ=0.30 的三个先导配置计入这 30 格。没有启动第二轮。
- 本次使用已有 open-loop 驱动和分析器，没有为获得更好结果改动核心协议参数。

## 实验口径

本地 macOS 单机、多进程；Anvil 执行链使用 chain ID 31337、Cancun、60M gas 上限和 1 秒出块。Pinomarket 固定 5 个节点；三个路径在同一工作站串行运行。每格预热 60 秒、测量 180 秒、排空最多 180 秒。B 为 4/8/16；λ 为 0.30/0.80/1.60 单/秒，另有 B=4、λ=0.40。相同 λ 下所有模式和 B 的计划轨迹 SHA-256 一致（每个 λ 各一条轨迹）。

保留各路径默认的自然出批规则。协议差异仍然存在：Direct 按 Pinomarket 固定入口组批；Common Registration 使用原有登记、共享队列及节点配额；Shutter + Primev 保留 10 秒 bid tick、三家 provider 门槛和 Keyper 解密流程。统一的是主机、订单输入、EVM 出块条件、测量时段和统计口径，不把协议内部排队、门槛或截止规则改成相同数值。

- EVM 吞吐量：180 秒测量窗口内观察到的成功 swap 数/秒；边界上可包含预热订单在测量期成交。
- 延迟：测量期计划到达且在测量结束加排空观察截止前成交的订单，从计划到达到成交的时间；平均值和分位数不包括未成交订单。
- 完成、明确拒单和协议终止率：分母均为测量期计划到达订单数，终止单独列出，不与拒单混为一类。
- 实际批量与满批率：测量期观察到的非空批次大小和大小等于 B 的批次比例。Pinomarket 的锁批与 Shutter 的 bid 属于各自协议阶段。
- 积压曲线按事件时间重建；“测量开始→排空结束”数值不能代替全过程曲线。排空后 backlog 为 0 不表示所有订单成交；已终止订单仍计为未完成。

## 主要观察

- **Direct** 在 λ=0.80 时吞吐量约为 0.77–0.80 单/秒且没有拒单；较大 B 会增加等待。在 λ=1.60、B=16 时达到 1.60 单/秒，完成率 100%、P95 为 17.2 秒。B=4 同负载下吞吐量为 1.11 单/秒，平均延迟 42.0 秒、P95 为 101.2 秒，显示批上限对该档表现影响明显。
- **Common Registration** 的 EVM 吞吐量在 λ=0.80 和 1.60 时分别约为 0.40 和 0.40–0.42 单/秒。明确拒单率从 λ=0.30 时的 20–26%，升至 λ=0.80 时的 47.2%，以及 λ=1.60 时的 73–75%；高负载下未完成主要表现为入口拒单，而不是测量结束仍有积压。
- **Shutter + Primev** 对批上限和 bid 形成条件敏感。λ=1.60 时 B=16 达到 1.69 单/秒、完成率 100%、P95 为 10.5 秒；B=8 为 0.81 单/秒、完成率 52.8%；B=4 为 0.42 单/秒、完成率 27.1%，另有 72.9% 订单在排空期限前终止。拒单为 0 不代表完成率为 100%。
- λ=0.30 时 Shutter 的成交延迟约 6.6–6.7 秒，低于 Direct 的约 9.3–10.1 秒；各路径的实际批量也不同，符合自然出批规则。
- 结果展示的是每格单次观测，不是重复实验均值。没有重复间方差或置信区间，不据此声称统计显著性。测量期 throughput、到达队列完成率和 drain 终态是不同口径，应结合查看。

## 文件与复现

- `matrix-status.json`：矩阵完整性检查。
- `summary.csv`：逐配置汇总；`proportional.csv`：同 λ 下路径比较；`runs.csv`：逐次运行及有效/失败状态。
- 指标图表含[成交吞吐](throughput.svg)、[平均成交延迟](mean_wait_s.svg)、[实际批量](mean_batch_size.svg)和[积压曲线](backlog.svg)。
- 完整运行归档保存在实验机的 `../matrix/`。每次尝试包含配置、环境、轨迹、逐单事件、批次、积压、回执和节点日志。公开的 [runs.csv](runs.csv) 列出全部尝试，包括中断的运行。
- 驱动与分析器：`scripts/open_loop/run.py`、`scripts/open_loop/analyze.py`；参数与定义详见 `scripts/open_loop/README.zh-CN.md` 及 `scripts/open_loop/SETUP.zh-CN.md`。

本机已经构建并准备好开发网时，可在仓库根目录以新输出位置复跑：

```sh
export FOUNDRY_BIN="$PWD/.tools/foundry-npm"
export PATH="$PWD/.tools/go/bin:$FOUNDRY_BIN:$PATH"
export CAST="$FOUNDRY_BIN/cast" FORGE="$FOUNDRY_BIN/forge" ANVIL="$FOUNDRY_BIN/anvil"
export PINOCCHIO="$PWD/bin/pinocchio"
export NO_PROXY="127.0.0.1,localhost"
export no_proxy="$NO_PROXY"
export PRIMEV_POSTGRES_BIN="$PWD/.tools/native/pg/bin"
export PRIMEV_BLOCK_SECONDS=1
caffeinate -i python3 -u scripts/open_loop/run.py --scope matrix --output runs/open-loop/reproduction
python3 -B scripts/open_loop/analyze.py --aggregate runs/open-loop/reproduction --out runs/open-loop/reproduction-summary
```

每次实验的二进制、源码摘要、主机信息和配置已写入对应 `environment.json` 与 `config.json`。若分享结果，遵照环境文档避免导出包含本机密钥的完整 Anvil 启动日志或私有开发网目录。
