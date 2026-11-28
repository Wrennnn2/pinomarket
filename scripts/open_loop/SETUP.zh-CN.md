# 三条路径持续来单实验的本地环境

以下命令从含有 `scripts/open_loop/run.py` 的仓库根目录，在 Bash 中执行。本次对照以 Pinomarket `dd57f4c9ddb6c3b8e65dbfa0055282eb63d64295` 为基线，带当前目录的开放负载驱动、观测代码和上游补丁。复现时应使用带这些文件的同一份源码，保存所用提交或补丁。每个运行目录的 `environment.json` 和 `config.json` 记录二进制摘要、版本、主机信息、基线提交和轨迹摘要。

## 1. 固定工具和上游版本

本机为 Apple M5、macOS 26.6.2、ARM64，使用 Python 3.9.6、Go 1.27.4、Foundry 1.7.1（`4072e48705af9d93e3c0f6e29e93b5e9a40caed8`），以及 Xcode Command Line Tools 的 C 编译器、Git、make。Pinomarket 市场使用 solc 0.8.24（`e11b9ed9`），原生环境部署使用 solc 0.8.26（`8a97fa7a`）。本机数据库使用 PostgreSQL 16.13。包内 Go 依赖按各项目的 `go.mod` 和 `go.sum` 解析。

| 组件 | 固定提交 |
|---|---|
| Rolling Shutter、Keyper、Shuttermint | [f16acd2](https://github.com/shutter-network/rolling-shutter/tree/f16acd2fbf8c041ee5ea279ceb54ac6b0b4003a9) |
| Shutter + Primev PoC sequencer | [54f88b6](https://github.com/shutter-network/primev-sequencer/tree/54f88b6e39824f54c88578734fec3d6076736562) |
| mev-commit bidder、provider、provider emulator、结算合约 | [79f1e93](https://github.com/primev/mev-commit/tree/79f1e932be5a3bfe7cd6c984be738c2d027e8bad) |
| Shutter 执行链合约 | [3b74317](https://github.com/shutter-network/contracts/tree/3b743179373a08390cd7da22256156b2da4af7a0) |

构建及部署脚本按上表拉取源码及固定子模块，应用 `scripts/primev-native/{rolling-shutter,sequencer,provider-emulator}.patch`。本机仅使用 loopback RPC。运行构建、数据库、节点和测试的 shell 需要能够启动子进程、绑定和访问本机 TCP 端口，首次下载还需要外网。受限执行器可对这些具体操作授权。以下变量同时适用于构建和运行。

```bash
set -euo pipefail
ROOT_DIR="$PWD"
export FOUNDRY_BIN="$ROOT_DIR/.tools/foundry-npm"
export PATH="$ROOT_DIR/.tools/go/bin:$FOUNDRY_BIN:$PATH"
export CAST="$FOUNDRY_BIN/cast" FORGE="$FOUNDRY_BIN/forge" ANVIL="$FOUNDRY_BIN/anvil"
export PINOCCHIO="$ROOT_DIR/bin/pinocchio"
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
export no_proxy="$NO_PROXY"
export GOCACHE="$ROOT_DIR/.tools/gocache" GOMODCACHE="$ROOT_DIR/.tools/gomod"
mkdir -p "$FOUNDRY_BIN" "$ROOT_DIR/.tools/downloads" "$ROOT_DIR/bin"
```

如果已有对应版本的工具，可直接将其放到上述路径。以下是 macOS ARM64 的安装示例。Go 压缩包、Solidity 官方二进制和 Foundry 可执行文件都校验本次使用的 SHA256。

```bash
downloads="$ROOT_DIR/.tools/downloads"
curl -fsSL https://go.dev/dl/go1.27.4.darwin-arm64.tar.gz -o "$downloads/go.tar.gz"
echo "91a44a2b8a716600ad94a4f143e156116620db8828086a6e3602291be9bd0bb4  $downloads/go.tar.gz" | shasum -a 256 -c -
tar xzf "$downloads/go.tar.gz" -C "$ROOT_DIR/.tools"
for tool in anvil cast forge; do
  archive="$downloads/$tool.tgz"
  url="https://registry.npmjs.org/@foundry-rs/$tool-darwin-arm64/-/$tool-darwin-arm64-1.7.1.tgz"
  curl -fsSL "$url" -o "$archive"
  member=$(tar -tzf "$archive" | awk -F/ -v n="$tool" '$NF==n {print}')
  tar -xOzf "$archive" "$member" > "$FOUNDRY_BIN/$tool"
done
for release in '0.8.24+commit.e11b9ed9' '0.8.26+commit.8a97fa7a'; do
  curl -fsSL "https://raw.githubusercontent.com/argotorg/solc-bin/gh-pages/macosx-amd64/solc-macosx-amd64-v$release" \
    -o "$FOUNDRY_BIN/solc-${release%%+*}"
done
(
  cd "$FOUNDRY_BIN"
  shasum -a 256 -c - <<'SUMS'
5c9f9aad323062b1c0421a63595741430acaea150da3611e38c45071e4cf4e28  anvil
eb9a9dc730a0f178556b90d39a30212375ee6e7c754fee96fa95b2723878e220  cast
e729589084ca2f1479354353d1ec3d4789451b577f4cdee4e7dc57cae64a38fa  forge
cc2d44c706905ccc382f484625dff61d741e0c24232d226f139a6835fc644f3f  solc-0.8.24
0ff016aef2396b12d1fc65429d8ea6cf53c2ee4b041bb8925644615ee1c30ab9  solc-0.8.26
SUMS
  chmod +x anvil cast forge solc-0.8.24 solc-0.8.26
)
go version
"$FORGE" --version
```

## 2. 编译和建库

官方 Go 代理在本机下载时发生过超时。实际的原生构建使用 `GOPROXY=https://goproxy.cn`，保留模块校验。可以使用网络可达的 Go 代理；代理选择不会修改本仓及固定上游声明的模块版本。

```bash
export GOPROXY=https://goproxy.cn
./scripts/go.sh build -o "$PINOCCHIO" ./cmd/pinocchio
"$FORGE" build --use "$FOUNDRY_BIN/solc-0.8.24"
scripts/primev-native.sh build runs/primev-native
```

本机没有 Docker，以下命令从官方 PostgreSQL 源码编译到项目私有目录，建立独立数据库集群。已有 Docker 的环境可按[原生部署说明](../primev-native/README.zh-CN.md)使用容器数据库，并省略 `PRIMEV_POSTGRES_BIN`。本机源码安装命令如下。

```bash
pgroot="$ROOT_DIR/.tools/native"
mkdir -p "$pgroot"
curl -fsSL https://ftp.postgresql.org/pub/source/v16.13/postgresql-16.13.tar.bz2 -o "$downloads/postgresql.tar.bz2"
echo "dc2ddbbd245c0265a689408e3d2f2f3f9ba2da96bd19318214b313cdd9797287  $downloads/postgresql.tar.bz2" | shasum -a 256 -c -
tar -xjf "$downloads/postgresql.tar.bz2" -C "$pgroot"
(
  cd "$pgroot/postgresql-16.13"
  ./configure --prefix="$pgroot/pg" --without-icu --without-readline --without-zlib
  make -j6
  make install
)
export PRIMEV_POSTGRES_BIN="$pgroot/pg/bin"
export PRIMEV_BLOCK_SECONDS=1
scripts/primev-native.sh setup runs/primev-native runs/primev-native-env "$FOUNDRY_BIN"
```

`setup` 启动执行链（18546，chain ID 31337，Cancun，60,000,000 gas）、结算链（18547，chain ID 31338，Prague）、Beacon 元数据服务（18548）及 PostgreSQL（15432），部署两套原生合约，注册三个独立 provider，为 bidder 充值，并分别初始化三个 Keyper 数据库。本地 Anvil 缺少 Primev 的 BLS 预编译，脚本在本机验证 BLS 证明后走原生注册表提供的管理员录入入口。执行链正常出块间隔为 1 秒，注册与预部署交易发生在计时前。使用新的工作目录复现完整初始化，重复使用既有目录时脚本会检查部署状态。

## 3. 短测和正式运行

实验驱动为每次 native 运行重新启动协议进程和 sequencer、设置该次 bid 上限，部署干净市场并预签独立钱包的交易。`setup` 结束后直接运行驱动即可，无需另行执行 `primev-native.sh up`。脚本依次确认 bootnode 已监听、bidder 实际连接并认可三个指定 provider、eon 公钥已经发布，随后记录上游 10 秒 bid 定时器与测量起点的相位。三个适配器在同一台机器串行运行。使用不同目录存放工程短测和正式样本。

```bash
python3 scripts/open_loop/run.py --scope one --mode shutter --batch 8 --rate 0.30 \
  --smoke --output runs/open-loop-smoke-native
python3 scripts/open_loop/run.py --scope matrix --output runs/open-loop
```

`--scope matrix` 执行本次单次重复的 30 个点，前三个先导点包含在内。`--smoke` 将预热、计量和排空分别缩短为 5、20、25 秒，结果仅用于调通。正式配置的预热为 60 秒、计量为 180 秒、排空最多为 180 秒。保持常规组批策略，native 保留 30 个执行块的纳入窗口。上游会对已超期、未入 bid 的订单标记终止。

## 4. 观测证据和本机私有文件

sequencer 的观测补丁在原有定时器触发、发送非空 bid 及订单进入过期状态时，输出源时钟、目标区块和按原顺序排列的交易哈希。Keyper 在验证签名、更新同一 bid scope 的投票表后记录 provider、digest、签名和交易哈希。投票分组同时绑定有序交易、区块和解密身份。驱动核对同一个 Keyper、同一个 scope 上的三家不同 provider，向 provider API 取出已解密交易，核对原始签名交易字节，转发 Anvil 并保存 EVM 回执。记录方不会为凑齐目标区块额外出块。每单耗时由同机驱动的单调时钟计算，补丁中的源日志时间是 Unix 墙钟。

可按以下白名单导出每次成功 native 运行的证据：

- 运行根目录的 `config.json`、`environment.json`、`trace.csv`、`events.jsonl`、`orders.csv`、`batches.csv`、`backlog.csv`、`metrics.json` 和 `receipt-audit.json`。
- `native/` 中的 `orders.json`（逻辑编号、地址、交易哈希）、`ready.json`（本机拓扑及公开注册信息）、`protocol-trace.jsonl`（按已定义字段提取的上述原生观测）、`deployment.json`、`receipts/*.json`、`chain-snapshot.json` 和 `inclusion-checks.json`。后者逐批对照实际区块与承诺区块，并比较实际交易索引顺序与 bid 顺序。

以下材料保留在本机。两条 Anvil 的完整启动日志实际包含开发账户私钥和助记词。`runs/primev-native-env/keys/`、`config/`（包括 `local.env` 和 Keyper TOML）、链状态、Shuttermint/Primev 节点状态和 `pgdata/` 包含账户、数据库凭证、P2P 或验证节点密钥等。协议程序原始 stdout/stderr 位于 `runs/primev-native/run-logs/`，部署日志、失败堆栈和命令输出也可能带有本机信息。分享时按白名单选文件，完整原生日志留在私有工作目录以便追查。`ready.json` 中只记录对应私有日志子目录的名称。

## 5. 运行结束后关闭

每次适配器退出时会关闭它启动的协议节点。导出和对账全部完成后，再关闭跨运行复用的两个 Anvil、Beacon 元数据服务与 PostgreSQL。先从本次 devnet 目录读取 PID，用 `ps -p PID -o command=` 比对路径、端口和链 ID，防止误用过期 PID。以下示例只会对与当前 devnet 命令行匹配的进程发送 TERM。

```bash
devnet="$ROOT_DIR/runs/primev-native-env"
for chain in 31337 31338; do
  pid=$(cat "$devnet/anvil-$chain.pid")
  cmd=$(ps -p "$pid" -o command=) || continue
  if [[ "$cmd" == *"--chain-id $chain "* && "$cmd" == *"--state $devnet/anvil-$chain.json "* ]]; then
    kill -TERM "$pid"
  fi
done
pid=$(cat "$devnet/beacon-metadata.pid")
cmd=$(ps -p "$pid" -o command=) || cmd=
if [[ "$cmd" == *"$ROOT_DIR/scripts/primev-native/devnet.py _beacon" ]]; then
  kill -TERM "$pid"
fi
"$PRIMEV_POSTGRES_BIN/pg_ctl" -D "$devnet/pgdata" -m fast -w stop
```

Docker 部署对应使用 `docker stop pinomarket-primev-postgres`。保留实验目录、数据库和链状态供复核。
