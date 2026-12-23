## Unreleased

- feat: R4 新增离线 AutoDL 关机与已结算逐笔账单核验，严格核对作业绑定、账期覆盖、唯一明细、毫元精度、有效费率与授权上限，并生成供 `research_msa2_client.py --receipt-file` 使用的核验回执；不访问真实服务或官方账单 API
