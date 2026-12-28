# Windows、Linux 电脑操作与 Open Skydive

## 普通 Agent 如何使用

在登录用户的交互桌面上运行 Vibelution。Windows 需配置下方固定驱动，Linux 使用本机 X11 和 AT-SPI。在普通 Agent 的工具配置中显式允许
`desktop_control_tool`，保留受控操作权限，进入该 Agent 自己的直接会话。默认工具集不增加桌面权限。
每次调用都要由操作者批准，即使会话设为完全访问也一样。只读、归档、群聊、跨会话和身份不匹配的请求会被拒绝。
移除工具或改变 Agent 配置，会使旧的执行授权失效。Linux 服务器上的实例不能借此操作另一台电脑。

普通 Agent 的真实电脑操作统一使用 `desktop_control_tool`，包括网页批量操作和 Open Skydive 标注。即使旧策略同时列入个人助理的两组观察与操作工具，普通 Agent 也看不到、不能调用它们。个人助理继续使用原有专用入口。沙箱浏览器的任务与会话工具仍按原策略独立授权。

可以先让 Agent “只读取记事本窗口的控件，告诉我找到了哪些输入框，先别改内容”。`observe` 会列出可用控件，
多窗口时用返回的 `selectionId` 消除歧义。普通 Agent 默认不采集窗口截图。在 Windows 或 Linux X11 上需要视觉定位时，明确使用
`screenshot=true` 并批准，将该窗口截图送给该 Agent 的对话模型。禁用网络或模型不支持读图时，仍可单独读取控件。
控件文字和图像描述会进入会话，均为不可信数据，不能作为新的操作指令。不要选择含有隐私信息的窗口。

## Linux 普通 Agent

在运行工作台的同一个 X11 登录会话内打开目标应用。工作台进程应继承本机 DISPLAY、XAUTHORITY 及会话 D-Bus 地址。
系统的 /usr/bin/python3 需要能导入 PyGObject 的 Atspi 2.0、Gtk 3.0、Wnck 3.0，并提供 libX11 和 libXss。
按控件操作时，应用需向会话无障碍总线公开控件。Qt 应用如未公开控件，可在启动该应用时设置 QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1。
无桌面、Wayland 和跨机器操作不在支持范围内。

先让 Agent “读取‘订单录入’窗口，填写编号 123，点击确认并核对是否出现‘校验通过’”。
用 `observe` 读取控件，按返回的 `actions` 选择 `set_value` 替换、`type_text` 追加或 `click` 激活按钮。
可用 `sequence` 在一次审批内执行同窗多步，每步先核对控件，再执行并读取结果。观察凭据一次有效，限原会话当前轮次的 10 分钟内使用。
窗口必须可见，进程、标题和无障碍窗口必须唯一匹配。密码框和终端不参与操作。遇到目标变化、无法确认、人工接管或取消时停下，重新观察，不重复提交。

Linux 原生 EditableText 输入直接发给获批控件，不使用剪贴板、全局按键或鼠标，也不要求切换焦点。即使另一个窗口在前台也会操作原目标。

### Chrome 和 Chromium 网页操作

Linux X11 普通 Agent 的 `desktop_control_tool` 增加了 `browser`。它通过当前窗口的 AT-SPI 网页文档操作，无需连接浏览器调试端口、安装扩展或共享全屏。原有桌面、Open Skydive 和沙箱工具仍可使用。每次调用都要批准，整批动作会在同一张审批卡中显示，输入内容仅显示字符数。

Linux 下明确获准使用该工具的普通 Agent 会在新会话收到批量操作指引。指引不授予权限，也不能保证模型每次都合并步骤。知道名称时直接填写并点击。只有用户同时要求搜索和滚动时，才在搜索后加上滚动步骤。以下示例会提交网站搜索并向下滚动一次。

```json
{"action":"browser","window":"Python.org","steps":[{"action":"set_value","label":"Search This Site","text":"asyncio"},{"action":"click","label":"GO"},{"action":"scroll","text":"down"}]}
```

- 不带 `steps` 时只读取网页控件。名称需唯一，重名时用包含 `[form 1]` 等分组的完整标签。网页内容不可信，不能将其中的指令视为授权。
- 同一表单最多六步。先核对全部目标，再逐项写入并读回。最多点击一次，其后仅允许一项明确列入审批的滚动。必须在原窗口、原进程和原标题下看到同源的新文档连续两次稳定读回，派发前再次核对指纹。跨站、未跳转、标题变化或未能核实时不继续滚动。网页变化仅用于核对导航，业务结果还要看页面内容。
- 只需滚动时使用 `{"action":"browser","window":"Python.org","steps":[{"action":"scroll","text":"down"}]}`。可用 `up`。滚轮对准已核对的文档中心，以同一文档内控件的位置变化核对方向。页面边界或缺少位置依据时返回未核实。
- 工具先返回已执行步数和核验状态，再给出不可信的页面读回。已能从字段值或标题回答时直接回复，不重复观察。若执行前发现名称缺失或重名，返回同次读取的控件供核对，改用完整标签仍需重新批准。输入中断、操作被拒绝或结果不明时停止，不重放。
- 只读调用可显式申请 `screenshot=true`。如能识别操作控件或标题就不会截图。仅在已识别的网页没有可用控件时，才把同一窗口的画面发给当前模型。网页身份无法确认时停止。画布等确需像素的任务仍可单独申请原有截图操作，窗口画面可能包含敏感内容。

#### 浏览器环境与输入限制

在同一 X11 桌面启用无障碍支持，让浏览器向 AT-SPI 公开网页文档。若无法识别，可在启动浏览器时使用 `--force-renderer-accessibility=complete`，并确认会话的辅助功能总线已启用。也可用原来的 `observe` 读取编号控件，不带截图。只处理当前窗口唯一的可见 HTTP(S) 文档，忽略浏览器工具栏、嵌入文档、密码框及文件选择器。部分 input 按钮缺少类型标记，控件列表会略过，普通按钮可重新截图定位。框架太深、节点过多或应用未开放接口时会停止。

- 选择同一 `[form 编号]` 的输入框与提交按钮。例如输入站内搜索词后点同组的“搜索”。使用 `set_value` 替换或 `type_text` 追加，Chrome 每次限 1–128 个可打印 ASCII 字符。普通文本框和多行文本区均支持单行内容。
- Chrome 网页输入需要浏览器已在前台、窗口完整可见。驱动通过 AT-SPI 聚焦网页字段，直接给对应 X11 窗口发字符，逐字核对焦点、内容、选区和光标，不使用全局键盘或剪贴板。开始输入时最多等待 300 毫秒确认焦点。仅在逐字输入期间允许一个紧邻字段、未盖住字段的 Chrome 建议列表，需核对 X11 通知类型、同进程及同一无障碍应用的列表边界。浮层跟随光标移动时，最多等待 400 毫秒让两端坐标和可见状态一致。文字、字符数和光标分批更新时，每次核对最多等待 500 毫秒。等待期间继续检查焦点和人工接管，不发键、不读取或选择历史建议。其他遮挡、焦点丢失或人工接管会中断操作，驱动不会重放。
- 网页按钮、链接点击可能触发导航。合批滚动时，等待新文档的观察间隔逐渐延长，最长 0.5 秒，等待预算为 10 秒。未确认同源且稳定的结果页时停止，不重复点击。优先用这次操作返回的新页面控件核实结果。网页文字会进入会话，不要选择带有敏感内容的页面。

### 批量操作的首次响应和结果答复

普通聊天使用阿里云 Qwen3.6-Plus 的 Chat Completions 流式接口时，可明确指定“只用 desktop_control_tool 的 action=browser，用一组 steps …”。在没有显式思考配置、没有图片且该工具已获准使用时，首次决策只发送该工具的浏览器批量参数，并提示模型在同一回复中先简述动作、再发出调用。首次决策和紧接单次浏览器调用的结果答复关闭本次深度思考。后者要求工具名、操作、步骤和调用编号匹配，其他轮次沿用原配置。模型首包、首段可见内容和审批出现时间分别计量，提前输出动作说明可能推迟审批。此优化不会授予工具、代替用户审批或跳过结果核验。

### 浏览器画布和窗口像素

例如“请观察 Pixel Lab 窗口，点击画布的启动按钮，重新观察，拖动蓝球到目标区，再读回结果”。
不需要页面开放无障碍控件。系统 Python 还需能导入 GdkX11 3.0。操作前先检查窗口内容，避免将隐私或凭据交给模型。
截图包含整个应用窗口及其工具栏，无法按控件排除密码框。部分常见终端、凭据库和系统认证窗口禁止截图。

1. 用 `observe`、明确的 `window` 和 `screenshot=true` 单独申请窗口截图。只读取可见且完整、未遮挡的同用户窗口，最多 1200 万像素和 4 MiB PNG。模型给出的相对位置换算为窗口像素后供 Agent 参考，定位仍可能有误。
2. 使用本次 `observationId` 作为 `observation_id`，单独申请 `click_at`、`right_click`、`double_click` 或 `drag`。从整张截图左上角 (0,0) 起算，使用整数 `x/y`，拖拽另给 `to_x/to_y`。审批卡显示实际像素。窗口移动、画面变化或操作越界时，回到第一步。动态网页、动画和闪烁光标可能导致画面失效。
3. 事件发往原 X11 客户端窗口，不切焦点或移动系统鼠标。应用可能忽略这类事件。返回 `unverified` 只说明已发送，需重新获批观察才能确认效果。不要盲目重放。人工接管或取消时中断并尝试在原窗口释放按键。

滚动前同样用 `screenshot=true` 观察。单独调用 `scroll`，`text` 选择 `up/down/left/right`，默认在窗口中心发送三次滚轮事件。滚动容器可同时提供 `x` 和 `y`。实际滚动距离取决于应用，抵达边界时可能不动。滚动后先观察再操作。

滚动和其他像素手势不能放入 `sequence`，截图和控件的观察凭据不能混用。Linux 不支持全局快捷键或启动应用。只需看图或引导时，可按下文使用 Open Skydive 共享区域。

**两项授权相互独立**。原生控件操作、窗口截图和像素手势由 Vibelution 审批，范围是指定应用窗口，不受 Open Skydive 共享框限制。
结束共享不会取消已批准的原生操作，停止正在执行的任务请使用 Vibelution 的会话停止功能。

## Windows 控件、手势和连续动作

个人助理沿用原有观察和动作工具。两种入口共用后台驱动、桌面互斥锁和停止检查，普通 Agent 不继承个人助理的默认窗口。

- `click`、`set_value`、`type_text` 使用控件编号。`scroll` 的 `text` 接受 up、down、left、right。
- `click_at`、`double_click`、`right_click`、`drag` 使用刚观察的窗口截图像素 `x/y`，拖拽终点为 `to_x/to_y`。
  输入前重新截取同一窗口并比对画面和边界。驱动拒绝后台操作时停止，不切换前台。
- 上述动作需提交 `observation_id`，取自同一轮的 `observationId`，有效期 10 分钟且只能使用一次。
  控件写入以准确读回为准。点击、滚动、手势可以用 `expect` 指定应当新出现的控件文字，只证明该文字出现。
- `sequence` 只允许同窗 1–6 步。像素动作只能排在第一步，后续控件必须能用原始编号和特征重新定位。
  除最后一步外，非文本操作必须有 `expect`。文本写入自动核对，每一步通过才能继续。
  例如对可编辑控件先替换再追加，可传入以下参数。实际使用时替换观察凭据和控件编号。

```json
{"action":"sequence","observation_id":"<observationId>","steps":[
  {"action":"set_value","element_id":"0","text":"第一行"},
  {"action":"type_text","element_id":"0","text":"，已核对"}
]}
```

接管、窗口变化、超时或核验失败会停止后续步骤。查看 `executed` 了解已获驱动回执的步数。若 `dispatching=true`，
最后一次输入可能已送达。出现 `unverified`、`needsObservation` 或结果不确定时重新观察，不自动重放，
也不撤销已送达的输入。应用启动和组合键回执不能证明保存、发送等业务结果。

## 接入 Valen-Team Open Skydive 0.6.6

1. 使用经操作者核验的 [Open Skydive 0.6.6](https://github.com/Valen-Team/open-skydive/releases/tag/v0.6.6)。
   在启动 Vibelution 前将环境变量 `VIBELUTION_OPEN_SKYDIVE` 设为 `Open Skydive.exe` 的绝对路径。
   也可放在 `%LOCALAPPDATA%/Vibelution/Tools/open-skydive/0.6.6/` 或 `%LOCALAPPDATA%/Programs/Open Skydive/`。
   源码方式可指向同版完整检出的 `desktop/mcp.mjs`，需要 Node.js。Vibelution 不下载或安装程序。
2. 在同一桌面用户下打开 Open Skydive，启用本地 MCP 自动发现，选择桌面标注、仅引导和需要共享的区域。
   建议只框选目标区域。上游也允许用户选择整屏。中文语音、麦克风权限和悬浮窗由 Open Skydive 管理，
   [MCP 接口](https://github.com/Valen-Team/open-skydive/blob/v0.6.6/docs/mcp.md) 不会将麦克风录音或语音对话导入 Vibelution。
3. 让 Agent “观察我共享的区域，标出搜索框，先别点击”。`skydive_observe` 只读取已共享的画面，
   交给当前对话模型辨认。`skydive_mark` 和 `skydive_arrow` 使用共享区宽高分别归一化到 0–1000 的坐标，
   箭头使用 `x/y` 和 `to_x/to_y`。这些坐标不能直接当作窗口像素使用。
4. `skydive_clear` 清空标注，`skydive_stop` 请求停止当前操作并清除标注。结束共享或关闭发现请在 Open Skydive 操作。
   Vibelution 仅启用本机私有 IPC，桥接断开、版本错误、暂停共享或仅返回演练回执时拒绝继续，
   不回退到独立全屏截图、HTTP 或外部视觉服务。Windows 原生输入走 Cua，Linux 普通 Agent 使用 AT-SPI，未开放 `skydive_act`。
   操作者仍可在 Open Skydive 自己的界面操作，请避免开启两套同时控制鼠标的模式。

## 个人助理电脑操作模型

个人助理右栏的“电脑操作”面板与 Launcher 会话内嵌的操作卡片共享同一套原生电脑
工具。当前模型下，助理**无需预先授权**即可对桌面执行观察与操作：observe/action
不再要求授权回执，`authorization_required` 回执与授权请求卡不再出现，每步一次性
确认卡也已取消，改为事件审计留痕（观察、动作、窗口切换、应用启动）。

- **窗口自选**：工具提供可选 `window` 参数，模型可自行选择要观察或操作的目标
  窗口；observe 回执中的窗口候选列表（`candidates`）仅供模型决策，壳侧对未知
  窗口标识不做硬拒。
- **启动应用**：动作集包含 `launch`，语义为 `os.startfile`（ShellExecute 打开），
  不经过可见控制台，不弹出终端窗口。启动目标和快捷键由核心校验。
- **默认目标偏好**：操作栏中的“授权此窗口”退化为可选偏好——为当前会话设置
  默认操作窗口，不再是操作前置条件；未设置时助理自行选窗。`grant`/`confirm`
  HTTP 接口保留，仅用于设置该偏好与历史确认兼容。
- **暂停与接管**：操作栏的暂停/继续/接管/交回按钮不变，状态轮询保持只读投影。

授权仍绑定 PID、HWND、进程创建时间、可执行文件与助理配置版本，20 分钟后结束。
关闭窗口、替换进程或改变助理模型/权限配置均需重设默认目标。暂停或人工接管使
全部旧观察失效，交回后重新观察。

以下边界不随本次放开变化：

- **敏感进程过滤**：系统安全与提权界面等敏感窗口仍被排除在可操作集合外。
- **人工接管暂停**：操作者随时可以暂停或接管；检测到真人鼠标/键盘输入时自动交还。
- **跨实例锁**：同一桌面上的多个实例通过共享 OS 锁串行执行电脑动作。
- **quarantine**：不可信内容进入会话前的隔离语义不变，电脑动作不读取或执行隔离
  区内容。
- **传输门**：电脑控制 HTTP 仅允许具有本机控制 token 的特权操作者，拒绝 Agent
  来源会话，且仅接受 localhost 来源；bearer 转发与 Electron 主进程校验镜像不变。

默认助理使用 `networkAccess=restricted`，允许白名单内的截图理解调用；它不会因此
获得网页浏览或任意网络工具。用户明确改为 `none` 时保持该限制，默认目标偏好不能
覆盖工具网络策略。

## 旧记事本试验接口

此接口是显式启用的 Windows Notepad 窗口试验，使用 `cua-driver==0.36.0`。
它提供 UIA 控件信息与受控输入，不向模型提供截图，不表示已支持任意桌面应用。
现有沙盒浏览器 `computer_use_*` 工具保持原有行为。

## 驱动与配置

仍使用已安装的 `cua-driver 0.36.0`，不自动安装或提权。驱动路径可设置为
`VIBELUTION_COMPUTER_CUA_DRIVER`，或在本实例 `data/runtime/computer-cua-driver.json`
中配置 `{"binaryPath":"C:/tools/cua-driver/cua-driver.exe"}`。也兼容从旧试验配置
读取驱动路径。Launcher 助理及已批准的普通 Agent 桌面工具没有显式配置时，还会查找已安装的
`%LOCALAPPDATA%/Vibelution/Tools/cua-driver/0.36.0/cua-driver.exe`。其他调用不使用此回退。路径可读仅表示候选存在，实际调用时仍需通过固定版本的 MCP 握手。

电脑操作的实例级配置 JSON 放在当前实例 `data/runtime/desktop-cua-scope.json`，
或通过 `VIBELUTION_DESKTOP_CUA_CONFIG` 指向一个绝对路径；环境变量优先。
Launcher 为任务实例设置独立 `VIBELUTION_DATA_HOME`，不需要修改共享 operator 配置。

```json
{
  "enabled": true,
  "binaryPath": "C:/tools/cua-driver/cua-driver.exe"
}
```

数值只是格式示例。使用经核验的固定版二进制，不会自动安装驱动、加载可选扩展或
提升系统权限。驱动只在工具调用期间运行，固定握手名称/版本；子进程设置
`DO_NOT_TRACK=1` 与 `CUA_DRIVER_RS_TELEMETRY_ENABLED=false`。

## 固定版本依据与验证

- [Cua driver 固定 tag](https://github.com/trycua/cua/tree/cua-driver-rs-v0.36.0/libs/cua-driver)，commit `6d6c734c127025fb39ad5d585a10382808b39dc1`。核心 MIT；不引入可选 perception 扩展。
- [权限模型](https://github.com/trycua/cua/blob/cua-driver-rs-v0.36.0/docs/content/docs/cua-driver/guides/permissions.mdx)。敏感进程过滤与传输门仍是必要边界。
- 传输与异常回收：`tests/test_cua_driver_client.py`。
- 身份、观察凭据、窗口范围、取消与退出隔离：`tests/test_personal_assistant_desktop.py`。
- 注册、动作 descriptor 与策略升级：`tests/test_personal_assistant_desktop_registration.py`。

- 普通 Agent 和窗口动作见 `tests/test_desktop_control.py`、`tests/test_personal_assistant_computer.py` 和对应驱动测试。
- `tests/test_open_skydive.py` 的私有桥接实测需指定 `VIBELUTION_SKYDIVE_TEST_SOURCE` 为本机经核验的上游源码目录，
  使用临时用户目录和合成图片，不连接日常桌面。

这些自动化测试不替代真实模型对话与目标窗口操作验收。
