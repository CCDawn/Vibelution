# Feedback（反馈与浮层）

## VChip

### 功能
状态/标签小片：过滤、分类等轻量元信息展示。默认采用 6px 小圆角与中性底色，不使用按钮式胶囊轮廓。

### 适用范围
- **适用**：列表元信息、非紧急状态徽章。
- **不适用**：强调状态条 → `VStatusChip`/`VStateSurface`；指标键值 → `VMetricChip`；可点击主操作 → 按钮。

| 场景 | 选择 |
| --- | --- |
| 标签/过滤 chip | `VChip` |
| 工作台状态 tone | `VStatusChip` |
| label+value 指标 | `VMetricChip` |

### 使用方式
```tsx
import { VChip } from "@/components/vui";

<VChip>pending</VChip>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| children / className | 文案与几何 | 不做主 CTA；短标签不使用大圆角 |
| tone | 语义 | success 保持中性；仅 warning / danger 使用语义告警色 |

### 非职责
- 不做可点击主操作。

### 实现落点
- `primitives/VChip.tsx` → `ShadcnChip`

### 反冗余
- Chip 通用；`VStatusChip`/`VMetricChip` 绑定工作台美学。

---

## VTooltip

### 功能
悬停/焦点时的短解释，把非关键说明外置到控件旁。

### 适用范围
- **适用**：图标按钮释义、截断字段全文、次要 hint。
- **不适用**：错误阻断说明 → `VErrorSummary`；持久帮助 → `VContextualHint` 或内联。

| 场景 | 选择 |
| --- | --- |
| 图标释义 | `VTooltip` |
| 标题旁「这是什么」 | `VContextualHint` |
| 表单错误 | 字段 error / `VErrorSummary` |

### 使用方式
```tsx
import { VTooltip, VIconButton } from "@/components/vui";

<VTooltip content="刷新状态">
  <VIconButton label="刷新" icon={...} onPress={...} />
</VTooltip>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| `content` | 提示文案 | 短句；关键信息勿只藏在 tip |
| `delay` | 鼠标打开前的等待，默认 320ms | 第一次放上去也要等够；到点前移开就不出现。键盘焦点仍立即打开 |

首次聚焦唤起提示浮层时，保留触发按钮或内部表单控件的焦点，不滚动虚拟列表；焦点已经移到其他控件时不抢回。空闲状态仍只挂载触发宿主。
鼠标按下、聚焦和点击期间保留原宿主；释放后再按鼠标等待时间挂载提示，避免吞掉首次点击或勾选。
提示正文仅供阅读，不参与鼠标命中；即使提示覆盖相邻列表项，点击仍交给下面的控件。需要点击、表单或可选择内容时使用 `VPopover`，不把交互放进 `VTooltip`。

### 非职责
- 不做必须先读完才能操作的主文案。

### 实现落点
- `primitives/VTooltip.tsx` → `ShadcnTooltip`

### 反冗余
- 禁止手写 `title=` 作为唯一无障碍解释。

---

## VContextualHint

### 功能
上下文帮助触发器（问号/信息），常与标题配对，提供「这是什么」的持久可发现帮助。

### 适用范围
- **适用**：面板标题旁说明。
- **不适用**：通用任意 hover tip → `VTooltip`。

| 场景 | 选择 |
| --- | --- |
| 标题旁帮助 | `VContextualHint` |
| 图标短释义 | `VTooltip` |

### 使用方式
```tsx
import { VContextualHint } from "@/components/vui";

<VContextualHint label="字段说明">{/* 内容 */}</VContextualHint>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| 触发器 + 内容 | 与 header 配对 | 文案可稍长于 tooltip；触发器只用轻描边问号，不加第二层圆框 |

### 非职责
- 不做通用 tooltip 替代一切 hover。

### 实现落点
- `primitives/VContextualHint.tsx`

### 反冗余
- 不新建 `VHelpIcon` / `VInfoTip`。

---

## VDialog

### 功能
模态对话框容器：打断主流程的编辑/说明，带遮罩与焦点陷阱。

### 适用范围
- **适用**：需打断主流程的确认/编辑表单。
- **不适用**：仅 yes/no 危险确认 → `VConfirmDialog`；非模态 → `VPopover`/`VTooltip`。

| 场景 | 选择 |
| --- | --- |
| 多字段编辑模态 | `VDialog` |
| 删除确认 | `VConfirmDialog` |
| 非模态短面板 | `VPopover` |

### 使用方式
```tsx
import { VDialog } from "@/components/vui";

<VDialog open={open} onOpenChange={setOpen} title="编辑">
  {body}
</VDialog>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| `open` / `onOpenChange` | 受控开关 | 关闭后焦点回触发器 |
| title / children | 标题与正文 | 正文内部可滚动 |
| `data-vui` | 定位锚点，透传到 Content | 缺省 `dialog-content`；挂载面（如命令面板、会话搜索）传各自锚点覆盖，e2e 用 `data-vui` 定位，不另设第二套定位通道 |

### 视觉与状态
- 居中由 Content 的 `left/top` 与 Tailwind `translate` 定位；CSS 动效只过渡透明度和缩放，避免在 keyframes 写入 `translate()` 覆盖定位。抽屉 recipe 保留 `!transform-none`。
- 内容面跟随主题 surface，浮层圆角 8px；header/footer 使用细 hairline 分隔，长内容只在正文区滚动。
- 保留 Radix Escape、键盘焦点约束、关闭后的焦点恢复与 scroll 行为。600px 及以下视口，内置关闭按钮的点击区域至少 44×44px；桌面保持紧凑尺寸。

### 非职责
- 不做抽屉；不做动作菜单（`VDropdownMenu`）。

### 实现落点
- `primitives/VDialog.tsx` → `ShadcnDialog`

### 反冗余
- 禁止 route 内 `fixed inset-0` 手写遮罩。
- 禁止为定位在 `data-vui` 之外再加平行的自定义锚点属性。

---

## VConfirmDialog

### 功能
标准确认对话框（危险/普通），统一删除、归档等不可逆操作的确认交互。

### 适用范围
- **适用**：删除、归档、不可逆操作确认。
- **不适用**：复杂多步表单 → `VDialog` + body。

| 场景 | 选择 |
| --- | --- |
| 危险确认 | `VConfirmDialog` |
| 多步编辑 | `VDialog` |

### 使用方式
```tsx
import { VConfirmDialog } from "@/components/vui";

<VConfirmDialog
  open={open}
  onOpenChange={setOpen}
  title="删除该项？"
  confirmLabel="删除"
  onConfirm={onDelete}
/>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| title / confirm / cancel | 文案 | 危险操作用 danger 确认 |
| `onConfirm` | 确认回调 | pending 时禁用重复点 |
| `onCloseAutoFocus` | Radix 关闭后焦点回调 | 删除等等待 composer 接管的场景可 `preventDefault` |

### 非职责
- 不做复杂多步表单。

### 视觉与状态
- 复用 `VDialog` 的 8px 浮层外形、细分隔线、键盘关闭和焦点恢复；危险 tone 只改变危险操作表达，不改动对话框层级。

### 实现落点
- 与 `VDialog` 同文件族

### 反冗余
- 禁止每个域一个 `XxxConfirmModal`。

---

## VDropdownMenu

### 功能
下拉菜单 / 右键锚定菜单：操作列表（含危险项），Radix 浮层对齐。

### 适用范围
- **适用**：按钮触发操作表；右键/坐标锚定上下文菜单。
- **不适用**：分段浏览 → `VTabs`；表单单选 → `VSelect`；复杂命令面板 → 域实现或后续 `VCommand`。

| 场景 | 选择 |
| --- | --- |
| 更多操作 | `VDropdownMenu` |
| 表单枚举 | `VStringSelect` |
| 分段 tab | `VTabs` |

### 使用方式
```tsx
import { VDropdownMenu } from "@/components/vui";

<VDropdownMenu
  trigger={<VButton variant="ghost">更多</VButton>}
  items={[
    { id: "edit", label: "编辑", onSelect: onEdit },
    { id: "del", label: "删除", danger: true, onSelect: onDelete },
  ]}
/>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| `trigger` / `items` | 触发器与菜单项 | danger 项视觉区分 |
| `position` + 受控 open | 右键锚定 | 虚拟 anchor |

坐标锚定菜单按 Escape 关闭后，焦点返回打开菜单前的控件，不聚焦虚拟 anchor。选择菜单动作或点击外部控件时，由目标控件接管焦点，关闭菜单不抢回。

### 视觉与状态
- 菜单项行高 28px，使用常规控件字号，不缩成微标注；菜单面采用 8px 浮层圆角、细边线和轻微控制面高光。

### 非职责
- 不做路由级导航本体；不做多级树 Sub（未暴露）。

### 实现落点
- `primitives/VDropdownMenu.tsx` → `ShadcnDropdownMenu`

### 反冗余
- 禁止手写 `role="menu"` + `fixed` 坐标面板平行系统。

---

## VPopover

### 功能
非模态浮层面板：trigger + 任意内容（短表单、说明、工具菜单体）。

### 适用范围
- **适用**：工具菜单、状态说明、短表单浮层、可滚动内容面板。
- **不适用**：纯操作列表 → `VDropdownMenu`；模态编辑 → `VDialog`；悬停短文案 → `VTooltip`。

| 场景 | 选择 |
| --- | --- |
| 非模态内容面板 | `VPopover` |
| 动作列表 | `VDropdownMenu` |
| 打断式编辑 | `VDialog` |

### 使用方式
```tsx
import { VPopover, VButton } from "@/components/vui";

<VPopover trigger={<VButton variant="ghost">详情</VButton>}>
  <div className="p-3">...</div>
</VPopover>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| `trigger` / children | 触发与面板内容 | trigger 需可 focus |
| `side` / `align` / `open` | 定位与受控 | 避免挡住主 CTA |
| `anchorRef` | 可选的所属表面锚点 | Radix virtual anchor；保留真实 trigger 的键盘焦点与关闭后返回；宽度可使用 `--radix-popover-trigger-width` |
| `onEscapeKeyDown` | 面板按 Esc 时的原生事件回调 | 内嵌编辑器可 `preventDefault()` 先取消字段编辑；其他状态保留 Radix 默认关闭行为 |

### 视觉与状态
- 面板沿用主题内容面、8px 浮层圆角与细边线；内部交互控件仍用对应 VUI primitive。

### 非职责
- 不做动作列表；不做打断确认；不做纯 tip。

### 实现落点
- `primitives/VPopover.tsx` → `ShadcnPopover`

### 反冗余
- 禁止 cluster + absolute + pointerdown / CSS hover 显隐平行系统。

---

## VHoverCard

### 功能
悬停展开的富预览卡片：指针停留/键盘聚焦时在触发器旁显示多段内容（标题、摘要、状态等），移开即收起。

### 适用范围
- **适用**：列表/轨道项的悬停预览（如会话 turn rail 摘要）、图标或短标签的扩展说明。
- **不适用**：一句话短 tip → `VTooltip`；需要点击交互的面板 → `VPopover`；动作列表 → `VDropdownMenu`；错误阻断说明 → `VErrorSummary`。

| 场景 | 选择 |
| --- | --- |
| 悬停富预览（多段内容） | `VHoverCard` |
| 一句话短释义 | `VTooltip` |
| 点击展开的面板 | `VPopover` |

### 使用方式
```tsx
import { VHoverCard, VButton } from "@/components/vui";

<VHoverCard
  content={<p>两段式预览正文…</p>}
  side="right"
  openDelay={120}
  closeDelay={80}
>
  <VButton variant="ghost">悬停预览</VButton>
</VHoverCard>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| `content` | 卡片正文（任意 ReactNode） | 富预览；关键信息勿只藏在卡片里 |
| `side` / `align` / `sideOffset` | 定位 | 默认 bottom/center/8；轨道场景常用 side |
| `openDelay` / `closeDelay` | 停留 120ms 才开、离开 80ms 收 | 密集列表必须有延迟，避免扫过即闪 |
| `width` | `default`（max-w-80）/ `wide`（min(26rem, 100vw-1.5rem)） | 正文两段以内用 default |

### 视觉与状态
- 预览面沿用主题浮层 surface、8px 圆角和细边线；正文使用常规可读文本，不以微型字号制造密度。

### 非职责
- 不做可交互面板（点击、表单）——那是 `VPopover`；不做纯短 tip。

### 实现落点
- `primitives/VHoverCard.tsx` → `ShadcnHoverCard`（与 `ShadcnTooltip` 同款 idle intent-mount，密集列表不预挂 Radix 浮层）

### 反冗余
- 禁止 CSS `:hover` 显隐手写浮层；禁止为预览再建第二套 hover 卡片组件。

---

## VToastProvider

### 功能
轻量全局瞬时反馈：把复制失败、操作结果等非阻断消息以短暂浮层提示给用户，不打断当前焦点与流程。`VuiProvider` 根内已默认挂载一份，业务通过 `useVToast()` 发送/关闭消息；无 Provider 时调用为安全的 no-op。

### 适用范围
- **适用**：短时、非阻断的操作结果或失败反馈（如复制回答/选区/代码/会话链接失败、保存成功提示）。
- **不适用**：需要用户确认或输入的阻塞错误 → `VErrorSummary` / `VConfirmDialog` / 表单字段内联错误；持久在场说明 → `VContextualHint` 或面板内提示；需要点击交互的浮层 → `VPopover`。

| 场景 | 选择 |
| --- | --- |
| 复制/保存失败，用户需要知道但无需处理弹窗 | `useVToast()` |
| 必须先处理的阻断错误 | 内联 `role="alert"` / `VErrorSummary` |
| 简短悬停释义 | `VTooltip` |

### 使用方式
```tsx
import { VButton, copyTextToClipboard, useVToast } from "@/components/vui";

function CopyControl({ text }: { text: string }) {
  const { toast } = useVToast();
  return (
    <VButton
      onPress={() => {
        void copyTextToClipboard(text).then((copied) => {
          if (!copied) toast("复制失败", { tone: "danger" });
        });
      }}
    >
      复制
    </VButton>
  );
}
```

| Prop / 方法 | 说明 | 设计注意 |
| --- | --- | --- |
| `VToastProvider` | 根反馈边界；`VuiProvider` 内置挂载 | 通常不直接手写；独立预览/测试可单独包裹。无 Provider 时 `useVToast()` 返回 no-op |
| `toast(message, options?)` | 入队一条消息并返回 id（无 Provider 返回 `null`） | `tone`: `info \| success \| warning \| danger`，缺省 `info`；`durationMs` 缺省 4000，`0` 表示需手动关闭 |
| `dismiss(id?)` | 关闭单条；不传 id 清空全部 | 手动关闭按钮复用 `ShadcnButton` |
| `maxVisible` | 同时可见上限，缺省 3；超出时丢弃最早的一条 | 队列有界，避免通知风暴 |
| `closeLabel` | 关闭按钮无障碍标签，缺省 `Close` | 调用方按界面语言传入 |

`role` 与 `aria-live`：`danger` / `warning` 用 `role="alert"` + `aria-live="assertive"`，其余用 `role="status"` + `aria-live="polite"`，并带 `aria-atomic="true"`。每条 toast 自动消退（可在渲染器内手动关闭），卸载时清理计时器。

### 非职责
- 不做 Promise 队列/撤销重试/操作按钮（需要动作时用 `VDialog`/`VConfirmDialog` 或后续扩展 API）。
- 不替代内联表单错误或 `VErrorSummary`；不做持久通知中心。
- 不引入 Radix Toast 或新依赖。

### 视觉与状态
- 固定视口位于底部居中，`z-[120]` 高于 `VDialog`（`z-[91]`）与浮层（`z-[100]`）；Portal/fixed 只在 `ShadcnToast` renderer 内实现。
- 表面使用 `--vui-surface-panel`、`--vui-radius-overlay`（8px）与 `--vui-elevation-overlay`；图标/边线按 tone 使用 `--vui-status-*` / `--state-*` 语义 token，跟随 `data-theme` 双主题继承。
- 文案使用 `text-vui-sm`；关闭按钮复用 `ShadcnButton`（ghost/compact/icon-only），无裸 `<button>`、无 CSS Module。

### 实现落点
- 源码：`web/src/components/vui/primitives/VToast.tsx`（`VToastProvider` / `useVToast`）
- Renderer：`web/src/components/vui/renderers/shadcn/ShadcnToast.tsx`（Portal、固定视口、自动消退与关闭按钮）
- 挂载：`web/src/components/vui/VuiProvider.tsx`
- 共享剪贴板：`web/src/components/vui/lib/clipboard.ts`（`copyTextToClipboard`，失败返回 `false` 不抛异常）

### 反冗余
- 禁止在 route/组件内手写 `fixed` toast 容器、独立计时器状态或第二套 toast 上下文；统一走 `useVToast()`。
- 禁止再引入 Radix Toast / 第三方 toast 库；失败提示与成功反馈保留各自既有内联状态外，新增复制失败统一走本组件。

根边界可用 `onToast(message, tone)` 观察一次已接收的提示。观察发生在 React 状态更新器外，历史由应用层筛选与保存，不增加浮层、队列或定时器。只提交可直接展示的提示文案，勿传入凭据或原始异常。
