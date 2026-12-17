## Unreleased

- refactor: Windows 后台 Git 的无窗口启动参数改为统一复用 scripts/windowless_subprocess.py 的公共实现，删除 core/infrastructure/no_console_git.py 里手拼的第二份副本，公开函数行为不变，并新增防回归门禁防止再次出现手拼副本。
- test: 三个「POSIX 宿主上模拟 Windows」的无窗口 Git 用例适配委托后的实现：模拟改为翻转 os.name 的同时，在 POSIX 宿主把 no_console_git.Path 重绑为 PosixPath（Python 3.12+ 的 pathlib.Path 按调用时 os.name 分派，否则会实例化出系统不支持的 WindowsPath）；断言与跳过状态不变，真实 Windows 宿主路径风味不变。
