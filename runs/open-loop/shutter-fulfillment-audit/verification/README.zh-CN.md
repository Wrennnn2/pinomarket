# Shutter + Primev 签名离线复核

基线 10 个 Shutter 配置共有 247 个非空 bid，每个 bid 均有三个不同配置内 provider 的签名承诺。对这 741 份记录，从本机 bidder 保存的完整 preconfirmation 重算了 bidder 和 provider 的两级 EIP-712 摘要，恢复签名地址，并与各次运行的公开拓扑、Keyper 日志、履约核对表比对。741 份全部相符。数据库还有 9 份不属于本矩阵的记录。结果和私有数据库副本的文件指纹见 `signature-verification.json`。

复核采用本地固定的 mev-commit 提交 `79f1e932be5a3bfe7cd6c984be738c2d027e8bad`。每条 Keyper vote 提供承诺摘要与签名，关联的 bidder 数据库存有签名所对应的 bid 字段以及重算 provider 摘要所需的材料。程序只输出计数。手工核查可参考：

- `runs/primev-native/mev-commit/p2p/pkg/preconfirmation/encryptor/encryptor.go`，第 67、278、341、365 和 406 行。Bid 摘要使用原始有序哈希串、块高、bid options 等字段；provider 摘要绑定 bid 摘要、bidder 签名和共享点坐标。签名域使用结算链 31338 和本地 PreconfManager 地址，目标块号指执行链。
- `scripts/primev-native/rolling-shutter.patch`，第 134 和 167 行。Keyper 校验签名发布者、给定摘要的签名及公共 scope。离线复核另外从 bid 原文重算摘要。
- `runs/primev-native/mev-commit/oracle/pkg/updater/updater.go`，第 276、288、331 行。Oracle 的 bundle 位置条件要求目标块内的连续位置和对应顺序，还检查成功/可回滚、获胜 committer 等。当前复核不调用 oracle。

对照中，把目标块加一，全部 741 次均得到不同的 bid 摘要。对所有非单笔的 738 份承诺交换前两个交易哈希，全部得到不同摘要。程序有意使用核对表的具体目标块及完整哈希序列来检验签名。这些计数含预热和排空。

## 从本地归档复核

在仓库根目录，从停止写入的基线 bidder 归档制作一个私有副本。数据库含私有材料，只在本机使用。下方命令只运行离线校验，无需 Ethereum RPC、PostgreSQL 或启动 devnet。需要基线的本地工具和依赖缓存。

```sh
project_root="$PWD"
audit_dir="$project_root/runs/open-loop/shutter-fulfillment-audit/verification"
private_snapshot="$(mktemp -d)"
cp -R "$project_root/runs/primev-native-env/primev-data/bidder" "$private_snapshot/bidder"
(
  cd "$project_root/runs/primev-native/mev-commit/p2p"
  GOWORK=off GOPROXY=off GOENV=off \
    GOCACHE="$project_root/.tools/gocache" \
    GOMODCACHE="$project_root/.tools/native/gopath/pkg/mod" \
    "$project_root/.tools/go/bin/go" run -mod=readonly "$audit_dir/verify.go" \
      -bidder-db "$private_snapshot/bidder" -matrix "$project_root/runs/open-loop/matrix"
)
```

实际核验的 stdout：

```text
runs=10 bids=247 traced_bids=247 expected_provider_commitments=741 verified=741 changed_height_checked=741 changed_order_checked=738 other_database_commitments=9
```
