# Product — Agent management

> 领域组合层：只服务 Agent 工作台。
> **禁止**在此重新实现按钮/输入；必须组合 VUI primitives。
> 设计选型同样先读 **功能 / 适用范围 / 使用方式**。

## Agent 配置编辑器

### 功能与适用范围
Agent 管理中的单 Agent 配置。复用 `VListDetailPage` 工作台和 `VSettingsFormPage` 表单 recipe，不新增控件或独立设计系统。

### 布局与控件
- 模型、基本、人物、任务、工具与记忆、委派与监督、运维直接呈现；窄屏分类可水平滚动。
- 表单内容最大宽度 640px，标签列 160px，列间距 32px。窄屏改为标签在上、控件在下；表单独立滚动，保存栏固定在下方。
- 字段使用现有 `VFieldRow` 与 VUI 输入、选择器；控件高 40px，窄屏 44px，6px 圆角、纯 panel 背景、细边框，无渐变和浮雕阴影。
- 模型选择使用 `VPopover` 中的搜索、服务商分组和候选列表；保留不兼容原因、不可用状态和添加模型确认。主模型及支持的思考强度直接显示，专用槽位折叠。
- 基本信息与权限策略分组；人物、任务、记忆及委派字段沿用同一布局，不显示重复引导段。真正的错误、冲突与阻塞状态保留。

### 保存边界
模型与基本配置各自保存和还原，保留另一组未保存字段。人物、任务、记忆、委派沿用各自已有保存权限、验证和冲突保护；既有模型库、提示词、工具页入口和运维确认仍可访问。

### 实现入口
`AgentSelectedDetailContentPanel` 负责分类；`AgentCoreConfigPanel` 与各配置面板复用 `agentConfigForm.styles.ts` 的局部几何样式。Tailwind 的 Agents route 入口明确扫描该样式模块。

## AgentPageHeader

### 功能
Agent 管理页顶栏：创建、刷新等域操作入口。

### 适用范围
- **适用**：Agents 管理页顶栏动作区。
- **不适用**：全局 app shell 导航；通用路由标题 → `VRouteHeader`。

| 场景 | 选择 |
| --- | --- |
| Agent 页创建/刷新 | `AgentPageHeader` |
| 通用页标题 | `VRouteHeader` |

### 使用方式
```tsx
import { AgentPageHeader } from "@/components/vui/...";

<AgentPageHeader onCreate={...} onRefresh={...} />
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| eyebrow / title | 页面识别 | eyebrow 与 title 语义重复时只显示 title |
| 创建 / 刷新回调 | 域动作 | 按钮用 `VButton` |

### 非职责
- 不做全局 shell 导航。

### 反冗余
- 不替代 `VRouteHeader` 成为全站顶栏。

---

## AgentFilterRail

### 功能
Agent 筛选侧轨：搜索 + 分组过滤器。

### 适用范围
- **适用**：Agents 列表左栏筛选。
- **不适用**：通用筛选轨（第二消费者出现前勿抽空 `VFilterRail`）。

| 场景 | 选择 |
| --- | --- |
| Agent 筛选 | `AgentFilterRail` |
| 通用 filter | 暂用 list 槽自组合 |

### 使用方式
```tsx
<AgentFilterRail query={q} onQueryChange={setQ} groups={...} />
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| query / groups | 搜索与分组 | 输入用 `VNativeInput`/`VInput`；默认计数与选中态使用中性色 |

### 反冗余
- 第二消费者出现前禁止空抽通用 FilterRail。

---

## AgentDenseList

### 功能
Agent 密集列表展示与选择 Agent。恢复选中项或切换 Agent 时，使对应行在可视区域内。选中项未变时，后台刷新保留用户的滚动位置。

### 适用范围
- **适用**：Agents 主列表。
- **不适用**：通用实体列表 → `VEntityList`；运维表 → `VDenseTable`。

| 场景 | 选择 |
| --- | --- |
| Agent 列表 | `AgentDenseList` |
| 通用列表 | `VEntityList` |

### 使用方式
```tsx
<AgentDenseList items={agents} selectedId={id} onSelect={...} />
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| columns / rows | 数据与选中 | 默认只显示名称、角色与异常状态；名称已包含角色时隐藏重复副行；头像、角色、计数保持中性，只有 warning / error 使用语义色 |
| bulkSelectionVisible | 批量选择入口状态 | 普通浏览时隐藏行复选框；用户显式进入批量选择后才显示，避免主列表长期被第二套选择层级占据 |

---

## AgentBulkActionBar

### 功能
Agent 批量操作条（多选后的操作带）。

### 适用范围
- **适用**：Agent 多选后的批量动作。
- **不适用**：单条行内操作；通用 toolbar → `VToolbar`。

| 场景 | 选择 |
| --- | --- |
| 批量启用/删除 | `AgentBulkActionBar` |
| 页级工具条 | `VToolbar` |

### 使用方式
```tsx
<AgentBulkActionBar selectedCount={n} onClear={...} actions={...} />
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| selectedCount / actions | 计数与操作 | 危险操作用 danger |

---

## AgentSummaryStrip

### 功能
Agent 汇总指标条。

### 适用范围
- **适用**：Agent 页摘要数字。
- **不适用**：通用指标 → 直接 `VMetricStrip`。

| 场景 | 选择 |
| --- | --- |
| Agent 汇总 | `AgentSummaryStrip` |
| 通用指标 | `VMetricStrip` |

### 使用方式
```tsx
<AgentSummaryStrip metrics={...} />
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| metrics | 汇总项 | 组合 MetricStrip 思路 |

### 反冗余
- 不要平行 SummaryBar。

---

## AgentWorkspacePanel

### 功能
Agent 三区工作台组合（filter + list + detail 编排容器）。

### 适用范围
- **适用**：Agents 工作台历史组合壳。
- **不适用**：新壳优先 `VListDetailPage` slots；本组件可缩为 slot 内容。

| 场景 | 选择 |
| --- | --- |
| 新主从页 | `VListDetailPage` |
| 既有 Agent 槽内容 | 本组件内容块 |

### 使用方式
```tsx
// 优先：
<VListDetailPage list={<AgentFilter+List />} detail={<Detail />} layoutId={...} />
```

| Prop / 槽位 | 说明 | 设计注意 |
| --- | --- | --- |
| filter / list / detail | 三区 | 迁移中逐步让位 recipe |

### 正式 Agents 页面编排约定

- 模块导航只切换 Agent / 提示词 / 工具 / 技能。新增与刷新归左侧目录：搜索框上方以 `VPanelHeader` 显示 Agent 标题，右侧组合 `ghost` 图标控件（新增为支持 ref 的 `VButton isIconOnly`，刷新为 `VIconButton`）；新增保持原 trigger id/ref 与向导关闭后的焦点返回，按钮提供可访问名称和提示，不在详情面板上方悬放蓝色主按钮。窄屏随目录显示，进入详情后通过返回目录访问。
- 桌面端保持目录 + 详情的可调分栏；检查器默认关闭，只在用户显式打开后占用第三层信息空间。
- `680px` 及以下改为 master-detail：目录与详情各自全宽，选择 Agent 后进入详情，详情顶部提供返回目录；带 `?agent=` 的深链接直接进入详情。
- 窄屏检查器使用右侧覆盖层，不能再次压缩详情栏；关闭检查器后保留当前 Agent 与页签状态。
- 详情只保留“总览 / 配置 / 运行”三个主签。总览组合 `VMetricStrip`、`VSurface`、`VStatusChip`，展示最多 8 项有效配置、6 条活动和 6 项关注点；运行数据必须来自正式查询，禁止用演示数字填空。
- 身份、团队、24 小时运行健康与待审批放在总览侧列；完整编辑表单、草稿版本和运行策略分别留在“配置”“运行”，避免同一信息在多个主签重复。

---

## AgentPermissionPresetControl

### 功能
权限预设选择控件（对话/编码权限档位）。

### 适用范围
- **适用**：Composer / Agent 权限预设切换。
- **不适用**：权限引擎/策略存储。

| 场景 | 选择 |
| --- | --- |
| 权限档位 UI | `AgentPermissionPresetControl` |
| 策略后端 | 服务层，非本组件 |

### 使用方式
```tsx
<AgentPermissionPresetControl value={preset} onChange={setPreset} />
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| value / onChange | 预设枚举 | 浮层用 VPopover 族 |
| context | 默认 `agent`；可选 `launcher` | 仅替换说明文案和菜单标题。Launcher 三档仅管理已授权项目，不扩大项目、ACL、toolPolicy 或全机文件/网络访问 |
| side / align | 默认延续 composer 向下右对齐 / settings 向下左对齐 | Launcher 输入框外权限行使用向上左对齐 |
| value=null | 尚无可信当前档位 | 禁用时显示「权限暂不可用」，不假定选中了任一档 |

列表支持方向键循环以及 Home / End 定位，Enter / Space 沿用 VButton，Escape 和焦点返回沿用 VPopover。普通 Agent 调用不传新增参数，文案、位置和已选档位行为保持原样。确认提权、保存、冲突和版本收敛归各场景的 owning hook，不放在共享控件内。

### 非职责
- 不做权限引擎。

## AgentCapabilityEntryPanel

### 功能

查看模板就绪度、运行环境与缺失工具，辅助填写工具策略草稿。

### 适用范围

Agent 详情中的能力诊断，遵守该 Agent 的权限与配置版本。

### 使用方式

在 Agent 详情中选择通用、编程、科研、资料或运维模板，显示所需工具的就绪数和逐项受限原因。轻量探测仅检查工作区、命令版本与策略，不能作为联网成功的证明。应用模板须确认并校验配置版本，不修改现有权限。仅因白名单缺失的项目才可勾选并填入原工具草稿，保存仍使用原配置入口。
