## Unreleased

- fix: 删除桌面壳打包的 `linux-arm64` 假入口。该模式此前在三处入口（`package.json` 脚本、`runDesktopPackage.js`、`build_desktop_shell_package.py --mode`）都被接受，但实现无条件拒绝（报「需要原生 Windows 构建」），拒绝分支之后还跟着永远走不到的死代码。
- 变更：`linux-arm64` 不再是合法打包模式，`package:linux-arm64:dir` 脚本、`electron-builder.json` 的 `linux` 配置块及发布/死分支一并删除；`dir` / `staging` / `unpackaged` 模式在 Windows 上的行为不变。
- 行为变化：传入 `linux-arm64` 现在按各入口现有的非法模式路径直接报错（`unsupported desktop package mode` / `Unsupported desktop package mode`），不再先报需要 Windows；非 Windows 主机上打包被拒绝的行为保留并有测试覆盖。
- 文档：`docs/ops/linux-bootstrap.md` 移除教用户运行 linux-arm64 打包脚本的「Native Electron Taskbar Launcher」一节，改为说明桌面壳打包目前仅支持 Windows；`docs/guides/install-linux.md` 同步更正两处表述（Linux 上用浏览器访问工作台）。
- 测试：删除只覆盖该假模式的 `desktopLinuxArm64Packaging.test.ts`（仍然成立的打包契约断言迁入 `desktopPackageScript.test.ts`）；非法模式用例改按新事实断言拒绝，并新增非 Windows 主机拒绝打包的用例（JS 与 Python 各一）。
- 范围说明：本次只移除 linux-arm64 假入口并更正文档，不实现 Linux 桌面壳打包；Windows 打包流程不变。
