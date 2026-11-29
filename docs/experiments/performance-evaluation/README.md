# Pinomarket 实验材料

## Performance Evaluation

- **Open-loop**。30 个配置，每配置 3 次有效运行，共 90 次。[完整性能报告](PERFORMANCE_EVALUATION.zh-CN.md) · [Key Findings](KEY_FINDINGS.md) · [逐配置统计](PER_CONFIG_STATS.csv) · [逐次数据](PER_RUN_METRICS.csv)
- **Closed-loop Full-batch**。27 次有效运行，共 864 笔订单。[实验方法](../full-batch/method.md) · [统计数据](../full-batch/curves.csv) · [图表](../full-batch/batch-curves.png)
- **Common Registration Window-size Sensitivity**。比较 W=8 与 W=16，W=8 在每个负载下各补测一次。[缩窗实验报告](../../../runs/open-loop/registration-window8/RESULTS.zh-CN.md) · [缩窗对照图](FIGURES/registration-window.svg) · [逐轮观测](EVIDENCE/registration-rounds.csv)

[性能图表](FIGURES/) · [证据索引](EVIDENCE_INDEX.md) · [Shutter 履约报告](../../../runs/open-loop/shutter-fulfillment-audit/AUDIT.zh-CN.md) · [逐次履约核验](SHUTTER_FULFILLMENT.csv)

## Security Evaluation

- **Front-running / Sandwich**。本地 Anvil 的明文与受保护批次对照。[Anvil 实验报告](../../ANVIL_EVALUATION.zh-CN.md#实测攻击对照)
- **Ordering Integrity**。已有插单、重排、重放及非法签名拒绝测试。[Anvil 实验记录](../../ANVIL_EVALUATION.zh-CN.md#实测攻击对照) · [BatchMarket 合约测试](../../../evm/test/Market.t.sol)
- **Single-node Failure**。三次端到端实验均通过单节点退出后的锁序、解密和 Anvil 结算核验。[安全性实验摘要](SECURITY_SUMMARY.md) · [完整实验报告](../security/SINGLE_NODE_FAILURE.zh-CN.md)
