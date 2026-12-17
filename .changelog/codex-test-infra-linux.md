# codex/test-infra-linux

- Linux 上跑全量测试不再中途崩调度：远端测试车道从 loadfile 改为按测试分发，超时改为只判挂死单测试失败（不再硬杀整个 worker），pytest-xdist 下限抬到 3.9.0（修复 worker 崩溃后补位收集的 KeyError）。
- assistant 运行时打包等 Windows 专属用例在 Linux 上自动跳过（新增 windows 标记，tests/conftest.py 收集钩子自动加 skip），不再出现 176 个假红（相关测试文件实测：基线 213 失败 1 错误 → 补丁后 38 失败、无新红）；Windows 上照常运行，无行为变化。
- pytest.ini 默认不再遇错即停（去掉 -x）：全量回归能收集全部失败，聚焦定位时手动加 -x 即可。
- 缺少可选科学栈依赖 h5py 时，challenge_cup DANDI000121 适配器测试在运行期跳过而不是收集报错。
