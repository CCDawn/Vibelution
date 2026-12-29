# 科研评审校验

在独立评审目录中调用 `validate_directory(directory)`，或把 `validate.py` 放到该目录后运行 `python validate.py`。输入为 `policy.json`、`preread.json`、`audit.json`、`report.json` 和 `decision.json`，示例见同目录测试夹具。

校验覆盖评审编号、证据字段、分数一致性、权重和各项决策。成功后生成 `kb_delta.json`，不会写入正式知识库或自动提升模型。校验失败时以本次错误和退出码为准，请勿复用旧输出。
