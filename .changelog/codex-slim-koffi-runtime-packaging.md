## Unreleased

- build: 桌面壳安装包只随 koffi 运行时真正需要的 8 个文件（koffi 的 package.json、index.cjs、src/koffi/index.cjs、src/koffi/src/static.cjs、MIT 许可文本 LICENSE.txt，以及 @koromix/koffi-win32-x64 的 package.json、index.js、win32_x64/koffi.node），不再把 koffi 两个包目录整个拷进应用，文档、C/C++ 源码、vendor 第三方头文件包、MSVC 导入库 koffi.lib、cnoke.cjs 安装期编译工具和更新日志一律不进包；打包脚本改为按允许清单拷贝，拷完后用子进程从应用目录真实加载一次 koffi，缺运行时文件时构建明确失败；app.asar 校验保留原有三段检查并新增反向断言，归档或 app.asar.unpacked 里出现允许清单之外的 koffi 文件即报错；按拷贝清单文件字节计，koffi 相关打包内容从 3,216,898 字节降到 1,376,289 字节，减少 1,840,609 字节。
