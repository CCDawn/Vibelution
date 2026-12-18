## Unreleased

- fix: 实时思考反馈归一化保留有界尾部窗口与原始长度，turnItem 下发最多 1200 字符的尾部正文并在截断时携带 `contentTruncated`/`contentLength`，展开不再冻结在前两行摘要。
