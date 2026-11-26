# codex/microcompact-error-class

## Unreleased

- fix: 输出里只是提到「错误」字样的正常工具结果不再被当作失败而免于压缩
- fix: 主压缩与微压缩共用的错误判定补读消息对象自带 status 属性的显式失败态，仅靠该标记的失败结果不再漏判；成功态与未列入清单的取值不算失败证据
