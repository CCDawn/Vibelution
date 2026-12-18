## Unreleased

- perf: 缓存序列化字节估算优先使用 orjson 生成紧凑 UTF-8 并按续字节还原字符长度，非标准值安全回退原 json.dumps/repr 逻辑，大快照称重显著加速且预算语义不变。
