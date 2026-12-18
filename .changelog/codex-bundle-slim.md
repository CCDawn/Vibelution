## Unreleased

- perf: 首包 CSS 壳排除已由 memory/Teams/Agents 路由样式条目覆盖的 VUI 子树，减少主样式表体积；聊天工作台将流式探针与帧绘制遥测、会话搜索、重跑文件选择对话框、工作台对话框与群聊面改为按需懒加载，降低 ChatCodingRoute 首屏脚本体积。
- perf: 会话视图将文件回显、文件回退对话框、查找条、分支对话框与轮次导航改为按需懒加载，降低 ConversationView 路由分块体积。
