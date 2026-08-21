# plc-dish — 培养皿与管家

一个隔离的模型培养环境，加一个站在外面盯着它的管家。
先专攻 PLC/博图，换领域只改 `config.json` 的 `domain` 和 `evalset` 两项。

## 三个阶段

| 阶段 | 内容 | 状态 |
|---|---|---|
| 一 | 管家 + 监控（看、记、快照、回滚） | **已完成** |
| 二 | 培养皿：断网容器、推理端、派发通道、评分 | **已完成并在跑** |
| 三 | 换掉 echo 后端接真模型，用真实数据做 CPT/SFT | 等语料与题库 |

**echo 后端的基线分是 0.2**（10 题关键词覆盖率均值）。它只回声不思考，
这 0.2 全部来自题干里本来就出现的词。接入真模型后必须显著高于 0.2 才算有效果——
这是一条真实的对照基线，不是摆设。

## 当前运行环境

| 项 | 值 |
|---|---|
| 宿主 | Windows 11 24H2 / 26100.9168 |
| 发行版 | Ubuntu-24.04（`D:\WSL\Ubuntu-24.04`，由 ubuntu-base 导入） |
| WSL 资源 | 内存 6 GB、磁盘 63 GB、CUDA 直通可见 RTX 4060 |
| 容器 | `dish`，`--network none`，语料只读挂载 |
| 后端 | `echo`（未接模型） |

## 架构

管家跑在 Windows 宿主侧，培养皿跑在 WSL2 的断网容器里。
**监控由管家内部的后台采集线程持续做**，MCP 工具只负责取最新缓存——
所以"随时监控"不依赖模型是否调用工具。MCP 本身是请求-响应，它不会自己盯着。

```
Claude Code ──MCP──> 管家(keeper) ──采集线程──> WSL2 ──> 培养皿容器(--network none)
                        │                                    模型 + 投喂的数据
                        └── logs/ledger.jsonl   投喂账本
                            logs/trace.jsonl    推理留痕
                            snapshots/          快照
```

## 关于"真空"

底座模型出厂前已在公开语料上预训练过，**"只见过你给的数据"在任何现成底座上都不成立**。
本项目实现的是**增量真空**：从进培养皿那一刻起不再接触外部知识，之后投喂的每一份数据
都在 `logs/ledger.jsonl` 里留下来源、哈希、时间、大小。

这是可验证的，而"只见过我的数据"不可验证。差别就是能不能拿出投喂账本。

## 权限边界

| 管家自动可做 | 必须你点头 |
|---|---|
| 看状态、读日志、记留痕 | 改配置 `dish_config_set` |
| 投喂登记 `dish_feed` | 换模型 `dish_load_model` |
| 打快照 `dish_snapshot` | 启停培养皿 `dish_power` |
| 回滚 `dish_rollback` | |

需要确认的工具不直接生效，进 pending 队列，`dish_approve` 放行、`dish_reject` 放弃。

## 培养皿怎么和管家说话

培养皿断网，没有端口、没有反向连接。唯一通道是挂载进容器的 `exchange/`：

```
管家 dish_ask/dish_eval ──写──> exchange/inbox/<id>.json
                                        │ runner 轮询
                        <──读── exchange/outbox/<id>.json
```

两侧都用「写临时文件再改名」，所以任何一方都不会读到写了一半的内容。
语料以只读方式挂进 `/corpus`，培养皿改不了投喂给它的东西。

## 重建环境

WSL 重启后 dockerd 不会自动起（没有 systemd），跑一条命令即可恢复：

```bash
wsl -d Ubuntu-24.04 -u root -- bash /mnt/c/Users/Honerable/Workspace/plc-dish/dish/wsl-setup.sh
```

## 这一路踩到的坑（都已修，记下来免得重踩）

| 坑 | 现象 | 结论 |
|---|---|---|
| `.wslconfig` 默认值 | 装两个包就 `No space left on device` | 原配置 `defaultVhdSize=512MB`、`memory=1GB`，已改 64GB/6GB |
| 硬链接快照 | 改完配置，快照里那份跟着变，回滚等于没回滚 | 小文件实拷，`save_config` 走原子替换 |
| `wsl --install` | 非交互环境下静默 exit 0，什么都不装 | 改手动下 rootfs + `wsl --import` |
| daily 版 rootfs | 导入报 `Failed to create dir 'var'` | 换 `releases/` 正式版；更优解是 `ubuntu-base`（28 MB，比 WSL 专用包小十倍） |
| `curl -C -` 续传 | 大小对、退出码 0，`gzip -t` 却报数据损坏 | 校验必须做内容级，不能只看大小 |
| Git Bash 路径转换 | `df -h /` 变成 `df -h C:/Users/Git/` | 加 `MSYS_NO_PATHCONV=1` |
| 多层引号 | `wsl -- bash -c '...'` 里的引号被打散 | 复杂命令写成 `.sh` 文件再执行 |
| 变量名撞车 | 容器被命名成 `DESKTOP-BUQ9C4C` | `NAME` 在 WSL 里已是主机名，改用 `DISH_CONTAINER` |
| format 里的 `|` | 容器在跑却报 `absent` | `|` 经 `bash -lc` 被当管道符，改用 `__` |
| wsl.exe 的警告 | UTF-16 中文警告混进命令输出，污染字段 | `autoProxy=false` 根治 + `wsl()` 里过滤 |

## 题库

`evalset/plc.jsonl`，当前 10 条 `source=seed` 的通用占位题，全部带 `keywords`。

**占位题不构成能力基线**。真正的基线要用淘宝订单里的真实报错和真实改法替换，标 `source=order`。
没有真实题库时，任何"学习曲线"都只是记分板。

## 待办

- 底座模型未选、未接入，`backend` 仍是 `echo`
- 语料未投喂（按约定由用户自己喂，走 `dish_feed` 登记进账本）
- 题库仍是占位题，需要用真实订单案例替换
- 接模型后容器要装 `transformers`+`torch` 或 `llama-cpp-python`（Dockerfile 里留了说明）
