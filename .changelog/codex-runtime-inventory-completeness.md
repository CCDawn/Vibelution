## Unreleased

- fix: 修正运行清单完整性判定——manager 缺席时全可观测的空 supervised/self-evolution 命名空间不再被判为 partial；session_turn 聚合 complete 改由各来源覆盖项推导；Journal 大文件改为有界尾部窗口检查（边界优先解析，只解析判定相关行，加宽与验证重读全部计费），真实数据量（362 个 journal 共 750MiB）下每轮约 192MiB 计费读取、热跑 0.8 秒完成完整认证，巡检不再被预算取消或误判降级。
