# 测试脚本使用说明

> 本文档描述 Vibelution 项目测试脚本的结构、使用方法和规范。

---

## 一、测试目录结构

```
tests/
├── __init__.py                    # 测试包标识
├── conftest.py                    # pytest 配置和共享 fixtures
├── test_runner.py                 # 统一测试运行器（pytest 封装）
├── prompt_debugger.py             # 提示词打靶测试（工具变更时必用）
├── simulate_lifecycle.py          # 沙盘生命周期独立验证脚本
├── select_tests.py                 # 影响面测试选择器
├── test_matrix.yaml                # 变更范围到验证命令的映射
└── test_*.py                       # pytest 测试文件集合，按功能面持续增长
```

---

## 二、测试分组

### 2.1 按被测模块分组

| 测试文件 | 被测模块 | 分类 |
|---------|---------|------|
| `test_*tools*.py` / `test_tool_*.py` | tools 与 tool execution/registry/policy | tools / infrastructure |
| `test_web_*.py` / route-specific tests | FastAPI routes、Web services、前端契约相关后端面 | web |
| `test_runtime_*.py` / `test_launcher_*.py` | Launcher、runtime manager、进程生命周期 | runtime |
| `test_memory*.py` / `test_*knowledge*.py` / `test_rag_*.py` | Memory、Knowledge、RAG、ACL 与检索 | memory |
| `test_team_*.py` / `test_*workflow*.py` | Teams、Team workflow、source extraction、paper note | teams |
| `test_config_*.py` / `test_model_*.py` | 配置、模型发现、provider 能力与兼容性 | config |
| `test_service_pack_path_literals.py` | service pack 路径字面量回归（防 extract 吃掉 `.jsonl`/`.json`） | structure |
| 其它 `test_*.py` | 按被测模块命名，优先靠 `tests/test_matrix.yaml` 和文件名定位 | module-specific |

Team workflow 行为用例实现在 `tests/_support/team_workflow/`，由 **五个 domain pack** 收集。与 routes pack 合跑时，source-collection 用例明显更重，使用 `pytest-xdist --dist load` 做测试级均衡；单域排查仍直接运行对应文件：

| Domain pack（`tests/`） | 实现 |
|------|-----|
| `test_team_workflow_structure_cases.py` | `cases_structure.py` |
| `test_team_workflow_source_collection_cases.py` | `cases_source_collection.py` |
| `test_team_workflow_experiment_cases.py` | `cases_experiment.py` |
| `test_team_workflow_research_knowledge_cases.py` | `cases_research_knowledge.py` |
| `test_team_workflow_remainder_cases.py` | `cases_remainder.py` |
| `helpers.py` | 共享 fakes（无模块级 `serial`） |

配套结构门（优先 fail-fast，不跑全量 SC 用例）：

| 文件 | 作用 |
|------|------|
| `test_team_workflow_facade_contract.py` | routes 包拆分 + facade / experiment_api re-export |
| `test_team_workflow_structure_packs.py` | pack 再导出契约 |

单域快速跑：

```bash
& '.\.venv\Scripts\python.exe' -m pytest tests/test_team_workflow_source_collection_cases.py -q
# 或直接打 support（文件名非 test_*.py，需显式路径）：
& '.\.venv\Scripts\python.exe' -m pytest tests/_support/team_workflow/cases_source_collection.py -q
```

Team workflow 矩阵并行（routes + 五域；PowerShell 请显式列出文件，勿依赖未展开的 `*_cases.py` glob）：

```bash
& '.\.venv\Scripts\python.exe' -m pytest `
  tests/test_team_workflow_routes.py `
  tests/test_team_workflow_structure_cases.py `
  tests/test_team_workflow_source_collection_cases.py `
  tests/test_team_workflow_experiment_cases.py `
  tests/test_team_workflow_research_knowledge_cases.py `
  tests/test_team_workflow_remainder_cases.py `
  -n 6 --dist load -q
```

HTTP routes 现位于 `core/web/routes/team_workflows/` 包（不再是单文件 `team_workflows.py`）。

---

## 三、使用方法

### 3.1 推荐验证顺序

日常开发优先从影响面选择器开始，不要默认直接跑整仓串行测试。每个逻辑修改批次只跑与影响面对应的最小 lint/compile/test；只有需要交付收口时才扩大证据范围：

```bash
# 根据当前分支相对 main 的变更给出分层验证建议
.\.venv\Scripts\python.exe tests/select_tests.py --from-git main

# 只输出可复制执行的聚焦命令
.\.venv\Scripts\python.exe tests/select_tests.py --from-git main --commands-only
```

推荐顺序：

`pytest.ini` 默认不配置遇错即停；聚焦定位单个失败时再手动加 `-x`。全量回归命令必须显式追加 `--maxfail=0`；selector 输出的 pytest 命令和 `test_runner.py` 启动的实际 pytest 子进程也遵守同一约束，避免健康审计在首个失败处提前截断。

1. 先跑 selector 输出的 focused 命令；所有 pytest 命令都会显式带 `--maxfail=0`。纯 `local-parallel` 规则中包含至少两个测试文件的 pytest 命令还会自动带 `--dist loadfile -m "not serial"`，worker 数不超过文件数且最多为 6；单文件命令保持串行。例外是已实测可安全按测试分发的 serial 套件（`tests/test_web_app.py` 回退批次、web-session-chat 路由/服务批次），它们带 `-n 4 --dist load` 且不排除 serial 标记（见 §3.4）。小改动不要因为迭代次数多而重复跑无关重量测试。
2. 如果输出 `local-parallel` 且需要扩大到 Python 全量回归，再跑本地 `pytest-xdist` 的完整 `not serial` 并发层。
3. 如果输出 `local-serial`，必须在本机串行补跑对应 Launcher、端口、真实进程、Git、config 或共享 workspace 测试。
4. 如果输出 `remote-distributed`，可以用服务器/Docker 分片加速 Python `not serial` 回归，但它不是完整 gate。
5. 如果输出 `frontend`，必须单独跑对应 Vitest/typecheck/build；Python 本地或远端测试都不能替代前端验证。普通 Web TS/TSX 使用增量 typecheck 和 changed-file Vitest；只有依赖、编译器、bundler、入口或静态资源等构建输入变化时才跑全量 Vitest + build。

#### Provider-scoped LLM 配置收敛

配置 schema v2、Provider catalog/discovery、protocol、migration 与 Provider-first 前端变更使用以下聚焦命令：

```powershell
& '<project-root>\.venv\Scripts\python.exe' -m pytest tests\test_llm_config_v2_integration.py tests\test_llm_config_schema_v2.py tests\test_model_config_migration.py -q
& '<project-root>\.venv\Scripts\python.exe' -m pytest tests\test_provider_config_service.py tests\test_provider_discovery_adapters.py tests\test_model_config_migration.py tests\test_config_redaction.py -q
npm --prefix web run test -- src/routes/configProviderLogic.test.ts src/routes/configRouteLogic.test.ts src/routes/ConfigRoute.layout.test.ts
npm --prefix web run build
```

这些自动化测试只使用 fixture 或临时目录；真实 operator config 的迁移、应用、回滚与 Launcher refresh 不属于自动化测试范围。

### 3.2 直接使用 pytest

```bash
# 广义串行全量，仅在发布前或定位复杂串行问题时使用
.\.venv\Scripts\python.exe -m pytest tests/ -v --maxfail=0

# 运行特定模块测试
.\.venv\Scripts\python.exe -m pytest tests/test_memory.py -v

# 按关键字筛选
.\.venv\Scripts\python.exe -m pytest tests/test_code_analysis_tools.py -v -k "diff"

# 查看当前 pytest 文件数量
.\.venv\Scripts\python.exe -c "from pathlib import Path; print(len(list(Path('tests').glob('test_*.py'))))"

# 仅在聚焦定位单个模块时遇错即停，不作为全量回归命令
.\.venv\Scripts\python.exe -m pytest tests/test_memory.py -v -x
```

### 3.3 使用 test_runner.py

```bash
# 批量串行运行完整测试（简洁模式）
.\.venv\Scripts\python.exe tests/test_runner.py

# 详细输出
.\.venv\Scripts\python.exe tests/test_runner.py --verbose

# 跳过慢速测试
.\.venv\Scripts\python.exe tests/test_runner.py --fast

# 只使用进程级并行执行可并行测试文件（排除 serial）
.\.venv\Scripts\python.exe tests/test_runner.py --parallel --workers 4

# 完整混合验证：not serial 并行 + serial 串行兜底
.\.venv\Scripts\python.exe tests/test_runner.py --hybrid --workers 4

# 快速并行：跳过 slow 和 serial 标记
.\.venv\Scripts\python.exe tests/test_runner.py --fast --parallel --workers 4

# 逐文件诊断：只在需要定位失败文件时使用
.\.venv\Scripts\python.exe tests/test_runner.py --per-file
```

`test_runner.py` 面向健康审计，会在构造实际 pytest 子进程命令时显式追加 `--maxfail=0`，保证批量运行收集同一批次里的多个失败；需要快速停在首个失败时，只对聚焦命令直接使用 `pytest ... -x`。

### 3.4 进程级并行策略

Vibelution 支持通过 `pytest-xdist` 做进程级并行。直接运行 pytest 和 `test_runner.py` 的默认入口仍保持串行，避免全局状态、真实工作区、端口和后台进程类测试被误并发执行；影响面 selector 对只标记 `local-parallel` 的规则会按显式测试文件数自动输出最多 6-worker 的并行命令，同时含 `local-serial` 的规则保持串行。

推荐入口：

```bash
# 直接使用 pytest-xdist
.\.venv\Scripts\python.exe -m pytest tests/ -n 4 --dist load -m "not serial" -q --maxfail=0

# 使用项目 test runner
.\.venv\Scripts\python.exe tests/test_runner.py --parallel --workers 4

# 使用项目 test runner 做完整混合验证
.\.venv\Scripts\python.exe tests/test_runner.py --hybrid --workers 4
```

并行策略：

- 通用默认用 `--dist load`，按测试粒度把用例发给空闲 worker；这也是 Linux 服务器车道的唯一实测可用模式（worker 被杀后 `loadfile` 补位收集会崩，见 §3.7）。
- `test_runner.py --parallel`、矩阵规则和 selector 的本地回退批次仍按文件分发（`--dist loadfile`），以降低同一文件内共享 fixture/全局状态的交叉风险；pytest-xdist ≥ 3.9.0 已修复 worker 崩溃后文件级调度崩溃的已知缺陷。
- 已实测可安全按测试分发的 serial 套件是显式例外：`tests/test_web_app.py` 从 155.8s 降到 55.8s/55.9s/59.5s（`-n 4 --dist load`，三次通过；队列/并发时序测试的等待窗口已放宽到 10s）；web-session-chat 三文件路由/服务批次从 176.7s 降到 54.4s/56.9s（`-n 4 --dist load`，两次通过）；`tests/test_web_runtime_routes.py` 从 47.5s 降到 26.2s/22.1s（两次通过）；`tests/test_web_config_routes.py` 从 60.3s 降到 24.8s/30.4s（两次通过）。这类文件仍保留模块级 `serial` 标记（不进入通用 `not serial` 批次），只在矩阵规则或回退批次里用显式 `--dist load` 覆盖。
- 在并行模式下排除 `serial` 标记；涉及真实进程、端口、共享全局状态、真实 workspace、外部 config 或 Launcher/runtime 生命周期的测试应标记为 `serial`。
- 需要完整验证时优先使用 `--hybrid`：先并行运行 `not serial`，再串行运行 `serial`，避免把并行子集误判为全量通过。
- 不把 `-n auto` 作为默认；本地开发建议先用 `--workers 2` 或 `--workers 4`，再根据耗时和稳定性调整。
- `test_runner.py` 会把并行 worker 数限制在目标测试文件数以内，避免小批次启动空闲 worker。
- 当目标文件数低于 worker 上限时，`test_runner.py` 还会识别模块级 `pytestmark = pytest.mark.serial`；若排除这些文件后只剩一个 `not serial` 文件，则保留 marker 筛选并跳过 xdist，避免无收益的进程启动开销。
- 广义全量回归仍应保留串行兜底；并行适合日常快速反馈和已标注边界的稳定子集。
- **Teams / team_workflow / structure packs** 未标 `serial`，应走 `local-parallel` 或 `test_runner.py --parallel`；不要误当成必须串行的 Launcher 层。
- **前端 Vitest** 默认 `pool=forks` + `fileParallelism` + `maxWorkers=50%`（见 `web/vite.config.ts`）；`test` 与 `test:parallel` 都保持该上限。全量：`npm --prefix web run test`；也可 `npm --prefix web run test:parallel`。

### 3.5 使用影响面测试选择器

`tests/test_matrix.yaml` 记录高频改动范围到验证命令的映射，`tests/select_tests.py` 根据变更文件输出建议测试命令。它不直接执行命令；对只含 `local-parallel`、不含 `local-serial` 的规则，以及多个未被矩阵认领且未标记 `serial` 的 changed test files，会输出最多 6-worker 的 `loadfile` 并行命令；显式 `serial` 文件拆到独立串行命令。单文件、非 pytest 命令和已有 xdist 参数保持不变。对已测得文件内明显不均衡的矩阵批次，保留明确的 `--dist load` 覆盖；对已实测可安全按测试分发的 serial 套件（`tests/test_web_app.py` 回退批次、web-session-chat 路由/服务批次），selector 会拆出独立命令并追加 `-n 4 --dist load`，不再排除 serial 标记，其余 serial 文件仍走串行命令。

选择器的三层默认语义如下：`always` 只有 `git diff --check`；无专项规则命中时的 `default` 只有轻量 `test_runner.py` smoke，不做全树 `collect-only`；`frontend-workbench`（UI）和 `frontend-non-ui`（API/types/i18n）都是逐文件 fallback，只有存在未被 Chat/Teams 等专项规则覆盖的 Web 文件时才保留。未映射的 Python 产品文件会用标准库 AST 沿产品 import 的反向路径寻找最近的“测试直接 import”边界；每条路径到达该边界即停止，因此不会膨胀为完整反向闭包。动态 import 或没有静态链路时仍输出 coverage gap，不把 smoke 当覆盖。专项可见 UI 规则仍必须保留 focused Vitest、VUI contracts、`fullStackApiBoundary` 和增量 `tsc -b`；非 UI 前端跑 `fullStackApiBoundary`、changed Vitest 与增量 typecheck。选择器输出的 Vitest 命令从仓库根执行并固定追加 `--root web`，TypeScript 则固定为 `node web/node_modules/typescript/bin/tsc -b web/tsconfig.json --pretty false`，因此不会误扫 `.worktrees` 或 `.runtime`。

```bash
# 手动输入变更文件并查看结构化结果
.\.venv\Scripts\python.exe tests/select_tests.py --changed-file core/web/services/session_service.py --json

# 从 git diff 读取变更文件
.\.venv\Scripts\python.exe tests/select_tests.py --from-git HEAD~1

# 只输出命令，便于复制到当前 worktree 执行
.\.venv\Scripts\python.exe tests/select_tests.py --from-git main --commands-only
```

使用原则：

- 先运行 selector 给出的聚焦命令，再按风险扩大到相关文件或全量回归。
- `validationLayers` 是验证边界和执行策略：纯 `local-parallel` 的 focused pytest 自动并发，`local-serial` 必须本地串行，`remote-distributed` 只是服务器加速，`frontend` 必须单独跑前端测试、typecheck 或构建。
- selector 输出的是建议，不替代工程判断；涉及 Launcher、真实进程、外部 config、Git 副作用或共享 workspace 的测试仍按 `serial` 边界处理。
- 没有规则命中时，默认只输出轻量 runner smoke 和 `git diff --check`；需要了解收集问题时再对明确的测试目标执行 `collect-only`，不把全树收集作为日常门。
- 新增高频模块或拆分测试文件后，同步补充 `tests/test_matrix.yaml` 和 `tests/test_select_tests.py`。

### 3.6 本地质量门

`scripts/local_quality_gate.py` 有三个 mode，按任务阶段选择：

- `commit`：由 pre-commit hook 自动调用，以 staged paths 驱动；只做 staged diff check 与 Python fatal Ruff。gate-definition 同时有 staged/unstaged 内容时拒绝提交；行为测试统一留给最终 closeout，避免同一批 gate 测试在 commit 与 closeout 重复执行。
- `closeout --base main --claim-id <claim-id>`：针对已提交且 clean 的 task worktree，在精确 HEAD 上执行一次完整 selector，绑定 `active/ready` claim、本地 `main` SHA、HEAD SHA、验证 toolchain 身份、命令和 merge preflight。selector 的 `.venv` 是逻辑命令；任务声明的依赖已由 integration `.venv` 满足时（两处 `requirements.txt` 字节一致，或逐条依赖均已安装且版本符合），只读复用 integration `.venv`，不要求任务树存在 `.venv`。依赖未满足时返回 `validation_toolchain_mismatch`，并在 detail 中点名未满足的条目。实现文件有变更时加载 reuse evidence schema 3：已定位小修可用 `LOCAL_ONLY`，需要仓外对照时用 `EXTERNAL` 并固定候选 commit/blob。
- `verify-manifest --manifest <path> --base main`：在进入 root local `main` fast-forward gate 前复核 manifest 的 schema、outcome、branch/worktree、main/HEAD/changed files、active claim、clean 状态、checks、验证 toolchain 身份、复用研究快照与固定候选 commit、allowlisted command 结果和 fast-forward ancestry。`passed` 是当前授权证据，不表示已经 merge。

日常收口从 root local `main` cwd 调用 `scripts/task_closeout.py --task-worktree <path> --claim-id <id> --agent-id <id>`。它只跑一次 selector，再短时有界等待 `integration/main`；若仍冲突，返回 `manifest_path` / `next_action=retry_with_manifest`，后续必须带 `--manifest`，不得重测。`stale_main` 会返回一次性 token；同步最新 `main` 后才可用 `--reserve-integration --stale-retry-token <path>`。`merged_cleanup_pending` 已经合入，只运行 `--cleanup-only --branch <branch>`，不再验证或 merge。

同一 HEAD、同一命令且相关源码、测试、配置和依赖未变化时，开发期复用已有通过结果。HEAD、命令、输入或本地 `main` 基线变化后必须重新验证；普通 pytest 输出和 Agent 文本报告不能替代 manifest。

首次配置或修复 hook 使用 `python scripts/git_hook_install.py`，把版本化引用守卫放在 Git common-dir；其他 hook 仍委托给当前 checkout。managed closeout 在合入前刷新守卫。`powershell -ExecutionPolicy Bypass -File scripts/doctor.ps1 -Json` 只读检查 `checks.validation_toolchain`、`checks.git_hooks_path`（含快照版本和内容）及固定修复命令，不会创建 `.venv`、Junction 或静默写 Git 配置。CI/`workflow_dispatch` 按需使用，不是默认日常本地闭环；remote push 也不是默认本地闭环的一部分。

Outcome 必须结合 mode 解释，每个组合只对应一个恢复动作：

| Mode | Outcome | 操作 |
| --- | --- | --- |
| `commit` | `passed` | 当前 commit 轻门通过，可继续 commit；该 mode 不生成 manifest |
| `commit` | `failed` | 修复 staged diff 或 staged Python fatal Ruff 的首个失败后重试 commit |
| `commit` | `gate_definition_dirty` | 整文件 stage gate-definition 或拆成独立 commit，再重试 commit |
| `closeout` | `passed` | 复核生成的 manifest 后进入本地 main fast-forward gate |
| `closeout` | `failed` | 先按当前 branch 修复非法 task branch/precondition；若已有失败命令，则按首个失败命令及其 `failureSummary` 修复后重跑 closeout |
| `closeout` | `stale_main` | 在任务 worktree 合并最新本地 main，解决冲突并重跑 closeout |
| `closeout` | `claim_conflict` | 修正或续期本任务 claim，不使用其他任务 claim，然后重跑 closeout |
| `closeout` | `dirty_worktree` | 提交或撤回本任务未提交内容，使 task worktree clean 后重跑 closeout |
| `closeout` | `merge_conflict` | 仅在任务 worktree 解决冲突并重跑 closeout |
| `closeout` | `unsupported_validation_command` | 修正 matrix 为允许命令族，不放宽到 shell，然后重跑 closeout |
| `closeout` | `reuse_research_missing` | 已定位小修记录 `LOCAL_ONLY`；需要仓外对照的任务记录 `EXTERNAL`，然后重跑 closeout |
| `closeout` | `reuse_research_invalid` | 修正 mode/任务绑定/本地 owner；EXTERNAL 再修候选 HEAD、clone、许可证或 source ref，重新记录后重跑 |
| `commit/closeout/verify-manifest` | `validation_toolchain_mismatch` | 当前 worktree 的 `requirements.txt` 有共享环境未满足的依赖（未安装、版本冲突，或无法静态校验的行）；按 detail 补齐共享环境后重跑，不得创建 Junction |
| `commit/closeout/verify-manifest` | `validation_toolchain_missing` | 修复 integration worktree 的 `.venv`，然后重跑；不要在任务 worktree 建链接 |
| `commit/closeout/verify-manifest` | `validation_toolchain_requirements_missing` | 恢复当前或 integration worktree 的 `requirements.txt` 后重跑 |
| `commit/closeout/verify-manifest` | `validation_toolchain_unhealthy` | 修复 integration `.venv` 的解释器健康状态后重跑 |
| `closeout` | `validation_node_modules_source_missing` | 在 root local `main` 安装缺失工程的依赖（例如 `npm --prefix web ci`），然后重跑 closeout |
| `closeout` | `validation_node_modules_link_failed` | 按 detail 手工创建 junction（PowerShell `New-Item -ItemType Junction`），然后重跑 closeout |
| `verify-manifest` | `passed` | manifest 与当前 task branch/worktree/HEAD/changed files 一致，main 仍新鲜且是 task HEAD 祖先，claim、clean 状态、checks 与 commands 仍有效，可进入 merge gate |
| `verify-manifest` | `failed` | manifest 不可读，或 schema/`outcome`/branch/worktree/HEAD/changed files/checks/commands 被篡改或不匹配；生成或选择正确 manifest，必要时重跑 closeout |
| `verify-manifest` | `stale_main` | 当前本地 main 已变化或不再是 task HEAD 祖先；回任务 worktree 同步最新 main，并重跑 closeout 生成新 manifest |
| `verify-manifest` | `claim_conflict` | manifest claim 已失效、缺失或不覆盖当前 changed files；修正或续期本任务 claim 后重跑 closeout |
| `verify-manifest` | `dirty_worktree` | task worktree 在 closeout 后出现改动；提交或撤回本任务内容，使 worktree clean 后重跑 closeout |

质量门只生成或复核合入前证据，不执行 merge、claim release、junction/worktree/branch 删除。冲突和 `stale_main` 都回 task worktree 处理；root local `main` 仅在 clean 且 SHA 仍匹配、所有验证已闭合时执行 `git merge --ff-only <task-branch>`。merge 成功后不等待 post-merge verification，立即清理可证明属于本任务的临时内容、claim、历史遗留 task-owned junction、干净 worktree 和已合并本地 branch；共享 integration `.venv` 永远不属于任务清理范围。

任务 worktree 缺少 selector 需要的 npm 工程依赖时，closeout 会在验证前自动为实际进入的工程（当前是 `web/node_modules` 与 `desktop/electron/node_modules`）创建指向 root local `main` 同名目录的 junction，并把链接源与创建时间记录进 manifest 的 `nodeModulesLinks`；这是上表「不得创建 Junction」条款（只约束 Python toolchain `.venv`）的唯一认可例外，不要当违规手工清理。源缺失时报 `validation_node_modules_source_missing`，链接已存在时是 no-op，清理端按既有 task-owned 链接生命周期删除（`scripts/task_closeout.py` 的 `TASK_OWNED_EPHEMERAL_PATHS`）。

### 3.7 使用服务器分布式测试

服务器分布式用于高吞吐 Python 回归：

```bash
.\.venv\Scripts\python.exe scripts/remote_test_runner.py --backend docker --distributed
```

边界：

- 只覆盖 Python pytest 的 `not serial` 子集。
- 模块级 `serial` 测试文件不会进入分布式目标清单。
- 远端命令固定用 `--dist load` 并追加 `-o timeout_method=signal`（Linux）：worker 被杀后 `loadfile` 的补位收集会以 `KeyError: WorkerController` 中断整场（pytest-xdist #1425，3.9.0 才修复）；signal 超时只判挂死的单测试失败，不像 pytest.ini 默认的 thread 超时那样硬杀整个 worker。`requirements.txt` 已把 pytest-xdist 下限抬到 3.9.0，requirements 哈希变化会自动重建远端 venv 缓存。
- 带 `windows` 标记的用例（assistant 运行时打包等）在远端 Linux 上由 `tests/conftest.py` 自动跳过，不计入失败。
- 不覆盖前端 Vitest、前端 build、Launcher/runtime 本地生命周期、Windows-only、真实端口/进程、operator config、Git 副作用测试。
- 远端失败时先看 `logs/remote_test_runs/<run-id>/remote-test.log` 和本地 `local-test.log`，定位首个失败分片后再聚焦复跑。

### 3.8 使用 prompt_debugger.py（工具变更时必用）

验证模型能够正确理解并调用工具。**每次添加或修改工具后必须运行**。

```bash
# 测试指定工具（如 shell_tools, memory_tools, search_tools）
.\.venv\Scripts\python.exe tests/prompt_debugger.py --tool shell_tools

# 运行内置测试用例集
.\.venv\Scripts\python.exe tests/prompt_debugger.py --suite

# 交互模式
.\.venv\Scripts\python.exe tests/prompt_debugger.py "你的测试 prompt"
```

验证标准：
- 模型能识别工具名称和用途
- 模型能正确解析工具参数
- 模型在适当场景下主动调用该工具
- 无幻觉调用（不该调用时不调用）

### 3.9 独立脚本 simulate_lifecycle.py

不调用大模型，验证生命周期防断裂加固：

```bash
.\.venv\Scripts\python.exe tests/simulate_lifecycle.py
```

测试内容：
1. CLI 命令错误检测
2. 记忆保存功能
3. 重启前强制快照
4. 数据库写入
5. workspace 结构完整性

---

## 四、测试规范

### 4.1 命名规范

- 测试文件：`test_<模块名>.py`
- 测试类：`Test<模块名>`
- 测试方法：`test_<功能名>`

### 4.2 conftest.py 共享 fixtures

```python
@pytest.fixture
def project_root():
    """项目根目录"""
    return Path(__file__).parent.parent

@pytest.fixture
def workspace_dir(project_root):
    """工作区目录"""
    return project_root / "workspace"

@pytest.fixture
def mock_llm():
    """Mock LLM 响应"""
    ...

@pytest.fixture
def test_config():
    """测试配置"""
    ...
```

### 4.3 添加新测试

1. 在 `tests/` 目录创建 `test_<模块名>.py`
2. 使用 pytest 风格编写测试
3. 导入被测模块
4. 运行 `pytest tests/test_<模块名>.py -v` 验证

### 4.4 隔离测试收尾（硬性要求）

任何隔离测试——无论由本仓库脚本、验收工具还是外部 harness 发起——结束时（含失败退出、超时中断）**必须主动关闭自己启动的全部隔离 Electron 实例，并释放临时环境**。测试收尾不杀进程，会在任务栏残留独立 Launcher 实例（隔离实例与产品锁按 userData 目录隔离是设计行为，问题只在收尾不干净）。

**关闭顺序**：
1. 先优雅关闭：对测试自有进程窗口调用 `CloseMainWindow`（或应用自身退出路径），等待其退出；
2. 超时（默认 10 秒）仍存活的，才对测试自有进程 `Stop-Process -Force` 兜底；**禁止 `taskkill.exe`**（无控制台红线）。

**验收标准**：测试结束后任务栏/进程列表无残留 Vibelution 窗口，无 TEMP 路径下的 electron 进程（产品本体在仓库检出或 LOCALAPPDATA，不在 TEMP）。

**自检与收尾命令**：

```bash
# 自检：只列出 TEMP 隔离残留实例，不关闭任何进程
.\.venv\Scripts\python.exe scripts/cleanup_isolated_test_instances.py --dry-run

# 收尾：先优雅关闭，超时后强杀；exit code 0 表示无残留或全部关闭
.\.venv\Scripts\python.exe scripts/cleanup_isolated_test_instances.py --apply

# 自定义优雅等待上限（秒）
.\.venv\Scripts\python.exe scripts/cleanup_isolated_test_instances.py --apply --timeout 20
```

**证据要求**：测试报告应附收尾证据（`--dry-run` 输出为空或 `--apply` 汇总全关闭），证明本次测试没有留下 TEMP 隔离实例。

---



## 五、测试框架组件

| 组件 | 职责 | 调用场景 |
|------|------|---------|
| `prompt_debugger.py` | 提示词打靶测试：验证模型对工具的理解和调用 | **添加/修改工具时必用** |
| `test_runner.py` | 单元/集成测试运行器：验证代码正确性 | 日常开发、提交前 |
| `simulate_lifecycle.py` | 生命周期验证：不调用大模型，验证防断裂机制 | 重启前必检 |
| `conftest.py` | pytest 配置：单例重置、隔离工作空间、共享 fixtures | pytest 自动加载 |
| `test_*.py` | pytest 测试文件集合：覆盖核心、工具、Web、进化、运行时和配置等模块 | 日常开发、CI |

---

## 六、测试覆盖率目标

| 模块 | 目标覆盖率 |
|------|-----------|
| core/infrastructure/ | ≥80% |
| core/orchestration/ | ≥80% |
| core/prompt_manager/ | ≥80% |
| core/restarter_manager/ | ≥80% |
| tools/ | ≥80% |
