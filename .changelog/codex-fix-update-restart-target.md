## Unreleased
- 修复未打包（unpackaged）桌面壳下「重启更新」反复提示有更新的问题：桌面壳换版判定只在打包壳（壳内冻结后端源码）时比较构建 provenance commit，未打包壳改用 `shellStale` 内容哈希作为唯一依据，避免每次提交后 commit 指针滞后不断触发换壳。
