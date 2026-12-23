# AutoDL 实例关机与已结算账单核验

`scripts/research_autodl_billing.py` 离线核验 AutoDL 实例关机记录和实际费用。它只使用 Python 标准库，不访问网络、AutoDL、凭据或运行时数据。

AutoDL 官方开发者余额接口只提供账号汇总金额。普通市场没有已证实的逐实例账单 API，因此本工具不定义或调用任何官方账单接口。可信操作者必须从 AutoDL 控制台或受信导出中取得**已结算明细**，保存原始导出，再按本指南规范化为逐笔 `statement`。余额差、报价估算、按小时单价推算的金额和手填总价都不能充当账单，规范输入也不接受这些字段。

## 严格输入

三份输入都是 UTF-8 JSON 对象，字段集合必须与下文完全一致，缺少或增加字段均拒绝。JSON 不允许重复键、浮点数、`NaN`、`Infinity` 或指数写法。整数必须是 JSON 整数而不是布尔值或字符串，且位于 `0..9007199254740991` 的安全整数范围内。金额统一以整数毫元 `milliCNY` 表示，`1 CNY = 1000 milliCNY = 100 分`，`1 分 = 10 milliCNY`。

### binding

`binding` 固定为以下 10 个字段，来自调度器已授权的作业绑定。

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `jobId`、`teamId` | string | `[A-Za-z0-9][A-Za-z0-9._:-]{0,63}` |
| `specHash`、`quoteDigest` | string | 64 位小写十六进制 SHA-256 |
| `instanceUuid` | string | `[A-Za-z0-9][A-Za-z0-9_-]{3,63}` |
| `machineId` | string | `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}` |
| `startedAtMs`、`deadlineMs` | integer | Unix 毫秒，`deadlineMs > startedAtMs` |
| `hourlyMills` | integer | 每小时有效上限，正整数毫元 |
| `maxTotalCents` | integer | 授权总上限，`1..1000000000000` 整数分 |

### shutdown

`shutdown` 固定为以下 6 个字段，只能由可信操作者查询 AutoDL 后填写，不能由执行器成功状态或停止命令返回值代替。

| 字段 | 约束 |
| --- | --- |
| `instanceUuid`、`machineId` | 必须与 `binding` 完全一致 |
| `status` | 必须是 `"shutdown"` |
| `stoppedAtMs` | 整数毫秒，必须满足 `startedAtMs < stoppedAtMs <= deadlineMs` |
| `observedAtMs` | 可信查询的观测时间，必须 `>= stoppedAtMs` |
| `sourceSha256` | 可信查询原始记录的 SHA-256，64 位小写十六进制 |

### statement

`statement` 是从 AutoDL **已结算明细**规范化得到的逐笔账单，固定字段如下。

| 字段 | 类型或值 | 含义 |
| --- | --- | --- |
| `schemaVersion` | 整数 `1` | 结构版本 |
| `currency` | `"CNY"` | 人民币 |
| `amountUnit` | `"milliCNY"` | 所有 `amountMills` 的单位为千分之一元 |
| `instanceUuid`、`machineId` | string | 必须与 `binding` 完全一致 |
| `periodStartMs`、`periodEndMs` | integer | 导出账单覆盖的完整账期，必须覆盖 `[startedAtMs, stoppedAtMs]` |
| `status` | `"settled"` | 以下明细全部是已结算记录 |
| `sourceSha256` | 64 位小写十六进制 | 规范化前原始已结算导出文件的 SHA-256 |
| `items` | 非空数组，最多 10000 项 | 唯一逐笔明细 |

每个 `items` 元素固定包含以下 7 个字段。

| 字段 | 类型或值 | 含义 |
| --- | --- | --- |
| `itemId` | string，`[A-Za-z0-9][A-Za-z0-9._:-]{0,127}` | 源明细唯一编号，数组内不可重复 |
| `instanceUuid`、`machineId` | string | 必须与 `binding` 完全一致 |
| `feeType` | 仅 `"gpu_rental"` | 只接受实例 GPU 租用费，额外费用类型直接拒绝 |
| `billingStartMs`、`billingEndMs` | integer | 该笔明细的计费区间，`billingEndMs > billingStartMs`，且位于实例区间内 |
| `amountMills` | 非负整数毫元 | 该笔实际已结算金额 |

`statement` 没有总价字段。核验器只累加 `items[].amountMills`，因此手填总价、余额、估算价或报价字段会因未知字段被拒绝。

示例：

```json
{
  "schemaVersion": 1,
  "currency": "CNY",
  "amountUnit": "milliCNY",
  "instanceUuid": "inst-00001-abcdefgh",
  "machineId": "machinea1",
  "periodStartMs": 1760000000000,
  "periodEndMs": 1760007200000,
  "status": "settled",
  "sourceSha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "items": [
    {
      "itemId": "settled-line-1",
      "instanceUuid": "inst-00001-abcdefgh",
      "machineId": "machinea1",
      "feeType": "gpu_rental",
      "billingStartMs": 1760000000000,
      "billingEndMs": 1760003600000,
      "amountMills": 1500
    },
    {
      "itemId": "settled-line-2",
      "instanceUuid": "inst-00001-abcdefgh",
      "machineId": "machinea1",
      "feeType": "gpu_rental",
      "billingStartMs": 1760003600000,
      "billingEndMs": 1760007200000,
      "amountMills": 1745
    }
  ]
}
```

## 如何导入

1. 在 AutoDL 受信控制台或导出入口取得该实例的**已结算明细**，范围要覆盖实例从启动到真实关机的完整生命周期。原样保存导出文件，对其原始字节计算 SHA-256，填入 `statement.sourceSha256`。PowerShell 可用 `Get-FileHash -Algorithm SHA256`，Linux 可用 `sha256sum`。
2. 保留每笔明细的来源唯一编号并映射到 `itemId`。只把实际结算记录写入 `items`，每条记录必须带真实的计费起止毫秒和实际金额。将人民币金额按十进制精确换算成整数毫元，禁止经过二进制浮点。若明细缺少起止时间或结算状态，应视为证据不足并停止，不能自行补造。
3. 保留导出中的全部费用。任何非 `gpu_rental` 的额外费用使核验失败，不能用删行绕过。`periodStartMs`、`periodEndMs` 填本次导出账期的完整起止时间，不能填分页查询窗口或遗漏跨账期的后半段。
4. 另按上文从可信关机查询生成 `shutdown.json`，从调度器作业绑定生成 `binding.json`。两份记录中的 `instanceUuid`、`machineId` 必须和 `statement` 一致。
5. 生成新的核验回执：

```bash
python3 scripts/research_autodl_billing.py \
  --binding binding.json \
  --shutdown shutdown.json \
  --statement statement.json \
  --out verification-receipt.json
```

CLI 只有全部核验通过才以退出码 `0` 结束，完整回执同时写入新建的 `--out` 文件并输出到 stdout。`--out` 已存在时拒绝覆盖，核验失败时也不会创建或改动回执文件。失败时 stdout 为 `{"ok":false,"error":{"code":"..."}}`，退出码非零。

## 核验规则

- 身份与证据：`shutdown` 和 `statement` 必须绑定同一 `instanceUuid`、`machineId`。`shutdown.status` 必须为 `shutdown`，`statement.status` 必须为 `settled`。摘要字段、非空逐笔明细、已结算状态和完整账期缺一不可。
- 时间：必须满足 `startedAtMs < stoppedAtMs <= deadlineMs`、`observedAtMs >= stoppedAtMs`。每条费用的计费区间必须完全落在 `[startedAtMs, stoppedAtMs]` 内。将所有明细按 `billingStartMs` 排序后，区间必须首尾衔接并恰好覆盖完整实例区间。重叠会以 `duplicate_charge` 拒绝，缺口或遗漏会以 `billing_gap` 拒绝，越界会以 `billing_outside_instance` 拒绝。
- 唯一性：重复的 `itemId` 返回 `duplicate_item`。`billingStartMs`/`billingEndMs` 不能为零长区间。`feeType` 仅允许 `gpu_rental`，其他类型返回 `fee_not_allowed`。
- 实际费用：`costMills` 只等于 `sum(items[].amountMills)`。有效上限同时满足两条精确整数不等式：`costMills * 3600000 <= hourlyMills * (stoppedAtMs - startedAtMs)`，以及 `costMills <= maxTotalCents * 10`。前者防止超过按有效每小时单价和实际用时计算的上限，后者防止超过授权总上限，全程不使用浮点。
- 舍入：`costMills` 精确保留毫元。整数分 `costCents` 使用 `ROUND_HALF_UP` 从毫元换算，即 `(costMills + 5) // 10`，半毫元进位。例如 `4745` 毫元换算为 `475` 分，同时仍保留 `costMills = 4745`。上限判断始终使用未舍入的 `costMills`。
- 摘要：`sourceSha256` 绑定外部原始导出的字节。回执中的 `bindingSha256`、`shutdownSha256`、`statementSha256` 是各自规范化 JSON 的 UTF-8 规范序列化摘要，规则为键排序、无多余空白、`ensure_ascii=False`、`separators=(",", ":")`、`allow_nan=False`。`statementSha256` 因此同时固定逐笔金额、账单区间和 `sourceSha256`。

## 核验回执

`verify_settlement(*, binding: dict, shutdown: dict, statement: dict) -> dict` 是纯函数：通过时返回字典，失败时抛出带 `.code` 的 `SettlementError`，不会返回成功结构。CLI 写出的整份回执与返回值一致，包含：

- `schemaVersion`、`ok`、`verified`
- `jobId`、`teamId`、`specHash`、`quoteDigest`、`instanceUuid`、`machineId`
- `costCents`、`costMills`、`rounding`、`currency`、`amountUnit`
- `bindingSha256`、`shutdownSha256`、`statementSha256`

调度器核验完成后，用回执顶层 `costCents` 作为 `scripts/research_msa2_client.py submit --cost-cents` 的值，并把整份 `verification-receipt.json` 交给 `--receipt-file`。客户端会对整份回执文件计算 SHA-256 并写入 `shutdownReceiptHash`。

## 信任边界

核验器离线验证规范化 JSON 的绑定、覆盖、金额和摘要关系。它能发现错误实例、重复行、账期缺口、超出有效上限、未结算、未关机以及附带成功的伪造输入，但无法独立重读原始 AutoDL 导出或证明可信操作者没有遗漏、篡改规范化内容。`sourceSha256` 只是把回执链接到操作者保存的原始文件，审计方仍需保留原文件并重算摘要。
