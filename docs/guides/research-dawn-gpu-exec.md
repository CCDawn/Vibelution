# Dawn GPU 本地实验执行端

## 输入

可信操作员在已由用户逐批授权并开好的 AutoDL 实例本机运行：

```text
python scripts/research_dawn_gpu_exec.py \
  --job-json <claimed-job.json> \
  --experiment-dir <trusted-experiment-dir> \
  --output-root <brand-new-output-dir> \
  --max-seconds <finite-positive-seconds> \
  [--stop-file <path>]
```

- `job-json`：Vibelution API 返回的已认领单作业快照，须为 `status=running`，且 `workerId` 为 `msa2-autodl-` 加 64 位小写十六进制。后缀即 `quoteDigest`。`specHash` 按 `ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False` 的 JSON SHA-256 复核。
- 作业规格须匹配 `entrypoint=dawn-p13`、`config={"provider":"autodl","scheduler":"msa2"}`、单卡 `gpu_count=1`、镜像、卡型与预约 `duration_hours`。这些字段只用于校验和固定参数，不能指定执行命令、任意路径或凭据。
- `experiment-dir`：操作员保证只读的可信部署目录，固定包含 `run_dawn.py` 和 `deployment-manifest.json`。清单字段为 `schema=vibelution-dawn-gpu-deployment-v1`、`jobId`、`teamId`、`specHash`、`quoteDigest`、`codeCommit`、`seed`、`dataVersion`、`baseCheckpointHash`、`checkpointPath`（目录内相对路径）、`entrypointSha256`、`image`、`gpuModel`、`gpuCount`。清单逐项绑定作业。实际基座检查点 SHA-256 必须等于 `baseCheckpointHash`，实际 `run_dawn.py` SHA-256 必须等于 `entrypointSha256`。
- `nvidia-smi --query-gpu=name --format=csv,noheader` 以无 shell 参数列表核对可见 GPU 数量和卡型（忽略 `NVIDIA`/`GeForce` 前缀差异）。测试仅 mock，不执行真实 GPU 查询。
- `output-root` 必须不存在、父目录存在且位于实验目录之外。用 `os.mkdir` 原子占位，防止复用同一输出目录。调度方需按作业固定该路径，另选目录无法保证防重。
- 有效时限取 `min(max-seconds, duration_hours * 3600)`，覆盖校验、执行与报告准备。`--stop-file` 出现即请求外部停止。

## 子进程与落盘

- 固定启动实验目录内的 `run_dawn.py`，不拼 shell：`sys.executable -E -B -X utf8 run_dawn.py --input <output>/input.json --output-dir <output>/result --checkpoint <base-checkpoint> --max-seconds <remaining>`。工作目录为 `result/`。
- 子进程只继承运行时允许列表环境（系统路径、语言、临时目录、CUDA 定位变量），不继承 token、API key、云凭据等父进程变量。
- `input.json` 使用 `schema=vibelution-dawn-gpu-input-v1`，包含已校验的 job/team/experiment、revision、specHash、quoteDigest、codeCommit、seed、dataVersion、baseCheckpointHash、image、gpuModel、gpuCount。
- 子进程必须退出 0，并在 `result/` 写出合法 `metrics.json`（1–128 个有限数值指标，键匹配 `[a-zA-Z0-9_./-]{1,96}`）和非空 `result/checkpoint.pt`。标准输出与标准错误写入受控 `execution.log`。非零退出、坏指标、缺失/非法检查点均拒绝出报告。
- POSIX 使用独立会话并 `killpg(SIGKILL)`。Windows 使用 Job Object 与 `TerminateJobObject`。超时、停止及退出清理都会终止剩余进程组成员。

## 输出

- 成功时写出 `input.json`、`execution.log`、`result/` 和原子生成的 `report.json`，并在 stdout 打印相同 JSON 片段，字段严格为 `specHash`、`quoteDigest`、`checkpointHash`（新检查点实际 SHA-256）、`logHash`（`execution.log` SHA-256）、`metrics`。
- 不输出也不伪造 `shutdownReceiptHash` 或 `costCents`。这两项由 msa2 在真实关机核对后按 `Report` 契约补齐。
- 退出码：0 成功，2 输入/绑定/路径/重放拒绝，3 子进程或产物协议失败，4 外部停止，124 有效时限超时。
- 失败后已占用的 `output-root` 保留现场并继续阻止盲目重放，由可信操作员核查后用新输出根重试。

## 假设与边界

- 实例由用户单独授权和开机，本脚本不抢卡、不 SSH、不联网、不暴露 HTTP，不续租、不计费、不关机。执行期间租约由 msa2 定时续租，丢租后由 msa2 写停止文件并负责失败上报。
- `codeCommit`、`dataVersion` 与容器 `image` 由操作员部署清单声明并绑定到 job。卡型和数量以 `nvidia-smi` 实测为准。脚本核对实际入口与基座检查点文件摘要，不扫描或重算整个代码库/数据集。
- 子进程是操作员预置的可信代码。脚本仅限制命令入口、参数、环境、输出路径与时限，不对其执行任意本地代码做额外沙箱。

## 离线回归

`tests/test_research_dawn_gpu_exec.py` 仅用标准库 unittest 与临时 `run_dawn.py` 真子进程，mock GPU，覆盖成功报告、非零退出、坏指标、缺检查点、重放、清单/作业/资产篡改、错误卡型/数量、危险路径、环境泄密、超时与外部停止的进程组清理。
