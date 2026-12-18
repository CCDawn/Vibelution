## Unreleased

- perf: 提交路径在冷加载 turn journal 时顺带生成 turn 迁移摘要与 terminal 集合并写入带文件/水位签名的解析前缀缓存，首次提交后的批量追加直接复用，避免对同一 journal 的第二次全量扫描；外部追加、原地修改或 rewrite 水位变化仍会失效重建。
