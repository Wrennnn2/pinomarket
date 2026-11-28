# 本地 Shutter + Primev 对照

`scripts/primev-native.sh` 编译并启动固定版本的官方 mev-commit bidder、三个 provider、官方 provider emulator、Rolling Shutter Keyper 和 Shutter + Primev PoC sequencer。Provider emulator 通过官方 gRPC 接受竞价，签名和承诺由各自的原生 provider 生成。实际出块仍由执行链的 builder／出块环境负责。

## 准备本地链与配置

有本地 Foundry 二进制目录及运行中的 Docker 后，可直接用 `setup` 部署和生成配置。

```bash
scripts/primev-native.sh build runs/primev-native
scripts/primev-native.sh setup runs/primev-native runs/primev-native-env /path/to/foundry/bin
scripts/primev-native.sh up runs/primev-native runs/primev-native-env/config
```

`setup` 启动本地执行链（18546）、结算链（18547）和 PostgreSQL（15432），部署两套合约，注册三个独立 provider 的质押和 BLS key，为 bidder 充值并初始化三个 Keyper 数据库。Anvil 缺少 Primev 的 `0xf0` BLS 预编译，因此先在本地验签，再使用原生 ProviderRegistry 的 `overrideAddBLSKey` 录入公钥。部署地址写入 `ready.json`，本地私钥和配置保存在 devnet 目录。Primev 的辅助 validator 服务使用本地 Beacon 元数据接口。该步骤只发送环境配置交易。

### 手动配置

需要运行中的本地 EVM 执行链、mev-commit 结算链 RPC，以及 PostgreSQL。两条链的 RPC 分别填进执行链和结算链配置。使用 Primev 的 [DeployCore 脚本](https://github.com/primev/mev-commit/blob/79f1e932be5a3bfe7cd6c984be738c2d027e8bad/contracts/scripts/core/DeployCore.s.sol) 部署结算合约，给三个 provider 分别完成 Stake 和 BLS key 注册，并给 bidder 向这三个 provider 充值。使用本地执行链上的 Shutter v2 KeyperSetManager 和 KeyBroadcast，配置并激活本次 Keyper set。每个 Keyper 使用独立的 PostgreSQL 数据库和密钥。Shutter 的本地配置和 Shuttermint 初始化可参照其 [本地部署目录](https://github.com/shutter-network/rolling-shutter/tree/f16acd2fbf8c041ee5ea279ceb54ac6b0b4003a9/play/manual) 和 [Primev Keyper 配置命令](https://github.com/shutter-network/rolling-shutter/blob/f16acd2fbf8c041ee5ea279ceb54ac6b0b4003a9/rolling-shutter/docs/rolling-shutter_primevkeyper_generate-config.md)。

将本地配置放入一个独立目录。

| 文件 | 使用方和关键配置 |
|---|---|
| `local.env` | 从同目录的 `local.env.example` 复制。填写本地 bidder 和三个 provider 的签名地址、sequencer 自身的 GossipSub Peer ID、bootstrap multiaddr、执行合约地址。 |
| `bootnode.yaml`、`bidder.yaml`、`provider-1.yaml` 到 `provider-3.yaml` | 官方 `mev-commit` YAML。分别配置 `priv-key-file`、`data-dir` 和各自的端口。bidder 和 provider 使用同一个本地 `bootnodes`、相同 network secret 和结算合约地址。三个 provider 的 `rpc-port` 对应 `PRIMEV_PROVIDER_GRPC`，并将 `shutter-sequencer-endpoint` 指向 sequencer 的 REST 端口（样例为 `http://127.0.0.1:18080`）。 |
| `keyper-1.toml` 到 `keyper-3.toml` | 官方 `primevkeyper` TOML。使用各自的数据库和私钥，`InstanceID`、P2P namespace、Shutter 合约地址要与 sequencer 一致。`[Primev]` 内填写结算链 RPC、ProviderRegistry 地址和部署区块。 |
| `shuttermint.toml`、`shutter-p2p.toml` | 官方 `chain init` 输出的 Tendermint 配置和官方 `p2pnode` 配置。Shuttermint genesis keypers 与执行链 Keyper set 一致。 |

## 启动

在本仓库根目录执行。Go 构建工具可通过 `PRIMEV_GO` 指定。

```bash
scripts/primev-native.sh build runs/primev-native
scripts/primev-native.sh initdb runs/primev-native ./local-primev-config
scripts/primev-native.sh up runs/primev-native ./local-primev-config
```

`initdb` 使用包含承诺门槛表的新数据库。启动后，待官方 bidder 能发现三个已注册的 provider，且 Shutter 完成 DKG 并发布 eon 公钥，再把已签名交易通过 sequencer 的 `eth_sendRawTransaction` 提交。已释放的交易可经官方 provider API 的 `GetDecryptedTransaction` 取得。

若已用旧补丁构建，请先在新的工作目录执行构建。容量预跑可用 `PRIMEV_MAX_BID_ORDERS=4 scripts/primev-native.sh up runs/primev-native ./local-primev-config` 启动。每个 bid 最多取 4 单，余单留待后续 bid，低负载时允许小于 4 单。保留上游 sequencer 每 10 秒尝试发 bid 的节奏。变量省略或填 `0` 时使用上游的组批行为。

## 发一笔交易并查看 EVM 回执

用 `cast`、`curl` 和 `jq` 在另一个终端做就绪检查。以下命令使用自动部署的默认端口和目录。等待 bidder 返回三个有效 provider，且链上的 eon 公钥返回非空字节。

```bash
DEVNET=runs/primev-native-env
EXEC=http://127.0.0.1:18546
SEQ=http://127.0.0.1:18545
PROVIDER=http://127.0.0.1:13623

curl -fsS http://127.0.0.1:13523/v1/bidder/get_valid_providers | jq '.validProviders'
KEY_BROADCAST=$(jq -r '.shutter.KeyBroadcast' "$DEVNET/ready.json")
EON=$(jq -r '.shutter_eon' "$DEVNET/ready.json")
cast call --rpc-url "$EXEC" "$KEY_BROADCAST" 'getEonKey(uint64)(bytes)' "$EON"
```

准备一笔为执行链签名的有效交易，保存为一行十六进制文本 `signed-tx.hex`。如果要复现买单，用已加入 `DirectMarket` 的本地账户签署 `swap(true, 100, 90)`。向 sequencer 提交后记录交易哈希。

```bash
SIGNED_TX=$(tr -d '\r\n' < signed-tx.hex)
TX_HASH=$(cast rpc --rpc-url "$SEQ" eth_sendRawTransaction "$SIGNED_TX" | jq -er .)
printf '%s\n' "$TX_HASH"
```

等同一笔竞价收齐三家承诺并完成门限解密，再查询 provider API。接口返回 `decryptedTransaction` 后，核对原始交易的哈希，再由本地中继提交到执行链。

```bash
RELEASED=$(curl -fsSG "$PROVIDER/v1/provider/get_decrypted_transaction" \
  --data-urlencode "tx_hash=${TX_HASH#0x}" | jq -er '.decryptedTransaction | select(length > 0)')
RAW="0x${RELEASED#0x}"
[ "$(cast keccak "$RAW")" = "$TX_HASH" ] && cast publish --rpc-url "$EXEC" "$RAW"
cast receipt --rpc-url "$EXEC" "$TX_HASH"
```

回执中的 `status`、`blockNumber` 和 `transactionIndex` 分别用于核对执行结果、承诺区块和交易位置。验收承诺区块时，本地单笔验证由脚本控制 Anvil 出块。默认定时出块时，手动转发可能错过目标区块。Ethereum builder 交付与 oracle 履约结算仍待联调。

## 解密门槛

Keyper 只接受本地配置指定的签名 GossipSub sequencer。官方 bidder 验证原始 preconfirmation，Keyper 再校验 bidder 和 provider 签名，并对同一个 bid digest、区块、交易顺序和解密 identity 统计三个不同的已配置 provider。重复签名只占一个名额。第三份有效承诺确认后，Keyper 将该批次交给原生 Shutter 门限解密服务。该本地配置以官方 bidder 和指定 sequencer 为承诺数据来源。

## 持续来单实验

持续来单驱动使用同一个本地 Keyper/Primev 环境，并为每次运行重启 bidder、provider、Keyper 和 sequencer、部署独立的 DirectMarket。准备执行链时统一设置 Cancun、60,000,000 区块 gas 上限及 1 秒出块。执行链监听 18546，结算链监听 18547。在运行驱动前执行：

```bash
PRIMEV_BLOCK_SECONDS=1 scripts/primev-native.sh setup runs/primev-native runs/primev-native-env "$FOUNDRY_BIN"
```

默认 PostgreSQL 来自 Docker。使用本机 PostgreSQL 16 的机器也可设置 `PRIMEV_POSTGRES_BIN` 指向包含 `initdb`、`pg_ctl`、`psql` 和 `createdb` 的绝对目录。相同的 setup 命令将在 devnet 私有目录初始化数据集群并仅监听 127.0.0.1:15432。数据库名称、三个 keyper 的表结构和连接协议在两种部署方式中相同。运行结束后可用 `"$PRIMEV_POSTGRES_BIN/pg_ctl" -D runs/primev-native-env/pgdata stop` 停止本机数据库。

每次实验先按独立钱包签好原始交易。驱动确认 bidder 实际连接三家指定 provider、它们均已注册、eon 公钥已经发布。主实验测量普通本地中继转发至定时出块 Anvil 的成交。每个成交批次由同一 Keyper 对同一 bid scope 核验的三份不同 provider 签名支持。观测补丁输出 bid 的交易哈希顺序、签名、过窗和 tick 事件；同一交易不得因未及时成交由客户端重新发单。原生 sequencer 默认的最长纳入窗口为 30 个执行块，超期被标为终止。

每次的 `native/` 子目录包含订单编号至交易哈希的映射、部署回执、就绪拓扑、原生事件和各单 EVM 回执。`inclusion-checks.json` 将承诺区块和顺序与实际区块、交易索引逐批对照。启动和协议组件的完整日志另存本机 `runs/primev-native/run-logs/` 对应目录。
