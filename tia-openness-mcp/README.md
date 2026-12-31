# 工业 Agent 工具层｜西门子博图 TIA Portal V21

本目录是独立运行的 MCP 服务，和上层仓库的离线问答实验分开使用。Agent 负责理解任务与选择工具，Node.js 通过标准输入输出接收 JSON-RPC 请求，C# 程序使用本机安装的 Siemens Openness API 操作离线工程。

## 从任务到验证

以“在工程副本导入一个带中文变量的函数并检查编译结果”为例，先核对目标工程和 PLC，读取变量表，再人工核查导入计划。经授权后执行导入，最后编译并查看错误路径与描述。导入成功和编译通过是两个独立的验收点。

开发时发现部分无 BOM 的 UTF-8 源码被按系统默认编码读取，导致中文标识符乱码。导入前补齐 UTF-8 BOM 后，在离线副本中创建 3 个中文变量并导入函数，PLC 编译 0 错误、0 警告。此处记录的是原项目的验证结果，未做实体 PLC 联调。

| 用途 | MCP 工具 |
|---|---|
| 定位工程与实例 | tia_find_projects、tia_instances |
| 读取设备、程序块、变量和画面 | tia_overview、tia_blocks、tia_tags、tia_hmi |
| 导出程序块与画面 | tia_export、tia_export_hmi |
| 按计划修改工程副本 | tia_apply |
| 编译与查看接口配置 | tia_compile、tia_interfaces |

## 先验证协议

在本目录执行以下命令。仅需 Node.js 18 或更高版本，无需安装第三方包和博图。

    node --check server.js
    node smoke.js

测试发送 5 条请求，检查握手、11 个工具的名称唯一性和输入结构、默认写入限制、空搜索目录与未知工具。它不验证真实工程操作。

## 本地构建与接入

1. Windows x64、TIA Portal V21 及配套 Openness、.NET Framework 4.8。按本机许可和管理员授权配置 Openness 访问。此处不分发厂商组件。
2. 在 PowerShell 中运行 .\build.ps1。若安装位置不同，在构建和运行进程中将 TIA_PORTAL_ROOT 指向 Portal V21 安装目录。构建产物为 bin/TiaProbe.exe。
3. 在可信的 MCP 客户端中使用 stdio，命令为 node，参数为本目录下 server.js 的绝对路径。建议先测试工具列表，再用脱敏的离线工程副本。
4. TIA_PROJECT_ROOTS 是分号分隔的默认搜索目录，默认留空。它不是访问控制边界。工具可接受调用方传入的路径，勿向不受信任的客户端开放。

公开版默认禁用 tia_apply；仅在人工审阅计划、备份工程且确认目标为独立副本后，才可在专用进程中将 TIA_ENABLE_APPLY 设为 1。编译可能改变工程状态，导出会写入本地文件。公开版移除了在线设备探测和下载实现。不要使用生产工程、私人凭据或真实客户数据进行演示。

## 源码导航

- [server.js](server.js) — 工具定义、参数分发、子进程与错误回传
- [TiaProbe.cs](src/TiaProbe.cs) — API 加载、工程读取与导出
- [TiaWrite.cs](src/TiaWrite.cs) — 变量、程序块与画面导入
- [TiaBuild.cs](src/TiaBuild.cs) — 编译结果与接口配置
- [smoke.js](smoke.js) — 本地协议验证
