# Provider

## VuiProvider

### 功能
VUI 根 Provider：挂载 `data-vui-provider="shadcn"`，划定主题/密度与设计 token 边界，并内置挂载 `VToastProvider` 供全应用使用 `useVToast()` 反馈。

### 适用范围
- **适用**：应用根（Workbench 已挂一处）。
- **不适用**：业务路由状态；第二套 UI 库 Provider。

| 场景 | 选择 |
| --- | --- |
| 应用根包裹 | 唯一 `VuiProvider` |
| 业务 store | 非本组件 |

### 使用方式
```tsx
import { VuiProvider } from "@/components/vui";

<VuiProvider>
  <App />
</VuiProvider>
```

| Prop | 说明 | 设计注意 |
| --- | --- | --- |
| children | 子树 | 全应用只挂一次 |

### 视觉与状态
- 交互强调色使用系统蓝：浅色主题 `#007aff`，深色主题 `#0a84ff`。
- 选中、焦点和主交互不得复用 success 绿色；绿色只属于明确的成功语义。

### 非职责
- 不做业务路由状态。

### 实现落点
- `VuiProvider.tsx` + `design/vui-provider-theme.css`（内部挂载 `primitives/VToast.tsx` 的 `VToastProvider`）

### 反冗余
- 禁止第二 Provider 包一层 Hero/其它 UI 库。

可选的 `onToast` 参数传给内置 `VToastProvider`，由应用层决定哪些提示进入当前窗口的近期操作。未传入时仅显示瞬时提示。
