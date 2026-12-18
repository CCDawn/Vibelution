## Unreleased

- perf(frontend): 延迟流式 trace 投影与文本长度统计，hidden/backlog 合并改为增量累计器并按最近 apply 耗时限制慢帧 catch-up，保留 final/stop/gap 语义
