## Unreleased

- fix: 修正运行清单完整性判定——manager 缺席时全可观测的空 supervised/self-evolution 命名空间不再被判为 partial；session_turn 聚合 complete 改由各来源覆盖项推导；Journal 大文件改为有界尾部窗口检查（含加宽与验证重读全部计费），真实数据量（362 个 journal 共 750MiB）下可完整认证，巡检状态不再被误判为降级。
