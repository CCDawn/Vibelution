# 操作反馈

## OperationFeedbackToasts

### 功能

全站通用操作结果通过一个不抢焦点的轻提示宿主反馈。保存、上传、应用、复制、删除成功显示三秒；失败和警告显示六秒，同时保留在本次使用的通知列表。轻提示淡入并稍作位移，结束时淡出；减少动态效果偏好取消动画。

### 适用范围

Workbench 与 Launcher 各页面的通用操作完成回执。字段校验、草稿未保存、按钮 loading、确认或授权弹窗以及聊天、任务和科研运行正文继续留在原位。系统异常沿用现有读取 owner 发布运行提醒，首次发生时才轻提示，轮询不重复弹出。

### 使用方式

`useOperationFeedback(source)` 在原操作完成或 catch 中显式调用 `success`、`error`、`warning`、`info`，不监听任意 Query 错误或 DOM。`report` 可提供有界详情、去重 key 和留存策略；成功默认不留历史，错误与警告默认留存。来源路由在 hook 渲染时绑定，使异步操作完成后仍指向原页面。

`App` 只挂载一个宿主。复用 `VSurface`、语义图标与 `VIconButton`，没有第二套设计系统或新增依赖。右上角位置低于窗口标题栏，窄屏受视口约束，最多显示三条。悬停、键盘焦点、窗口失焦或不可见时暂停消失，恢复后保留完整阅读时间；关闭按钮随时可用。成功使用 status，失败使用 alert，均不自动移动焦点。

轻提示以 `data-vui="feedback-toast"` 加入既有原生网页遮挡保护；出现期间撤下 WebContentsView bounds，关闭后恢复，防止原生网页盖住 DOM 提示与关闭按钮。

### 非职责

仅界面回执，不修改 Session、Journal、worker、SSE、transcript、业务执行结果或 operator 配置。不会自动重试写操作。参考 [shadcn toast](https://ui.shadcn.com/docs/components/sonner) 的单宿主与语义分类，以及 [WAI-ARIA](https://www.w3.org/TR/wai-aria/) 的状态播报语义；产品控件仍由 VUI 提供。

## OperationNotificationsList

### 功能

在顶栏现有通知入口内展示需要回看或处理的问题，提供来源、结果、时间、重复次数、按需错误详情、查看位置、已读和清空。

### 适用范围

只承载当前窗口使用期间的操作反馈历史。模块内存是唯一界面状态，切换路由和来源组件卸载不会删除记录；窗口重开或整页重新加载时清空，不写 localStorage、sessionStorage、后端或项目广播时间线。项目广播保留自己的读取与已读语义。

### 使用方式

Workbench 复用顶栏 Bell 的 `project_notices` 面板，Launcher 复用 `LauncherNotificationTopbar`。后者的 `embedded` 模式用于工作台面板，复用同一份运行提醒列表与恢复动作，避免另建通知入口。通知未读参与既有顶栏标记；列表显示后由用户标为已读，也可全部已读或清空。

同一来源、页面、级别与消息的重复问题合并为一条，更新时间和次数并重新标未读。活跃运行提醒继续显示实时的当前恢复动作，其历史记录暂不重复显示；恢复或离开来源后保留历史。历史记录只提供回到来源位置，不保留可能失效的写操作回调。

### 实现落点

`app/operationFeedback.ts`、`app/OperationFeedbackToasts.tsx`、`app/OperationNotificationsList.tsx`；按钮、导航链接和错误详情均组合现有 VUI 产品 API。各业务 owner 负责区分校验、进度与操作结果，禁止全局自动拦截所有异常。
