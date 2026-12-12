# server211 远程 slide 部署与验收（2026-11-12–14 历史记录）

当前后端已于 2026-11-23 部署到 `/root/PatchVis-PatchMode`，使用新版坐标工作台。当前路径、运行方式和验收结果见 [Patch mode 部署记录](server211-patchmode-deployment.md)；本文保留旧版部署和验收历史。

2026-11-13 已升级远端服务，完成“选择 server211 → 新建目录工作区 → 自动识别 → 浏览切片”的实际验收；CLWD 的 408 张 SVS 全部登记成功。原有只读来源仍兼容，原件保留在服务器，未创建 patch；实际图像显示采用抽查验证。

## 现在如何使用

2026-11-13 已更新 server211 后端，并完成服务选择、远程目录工作区和自动识别验收。打开 <http://127.0.0.1:8003>，右上角选择 **server211**，左上角工作区选择 **CLWD**，在 **Slide mode** 点击切片。工作目录为 `/root/LungWSI/CLWD`，自动识别 **408/408、失败 0**。工作区保存最近打开的切片与视区；本次已实际验证 WSI-300.svs 显示、保存、服务来回切换和刷新恢复。完整记录见 [目录工作区验收](directory-workspaces.md)。

原来的 **server211 · 远程 Slide 验收** 工作区仍保留在 **本地** 服务下，使用旧的只读来源 **server211 · CLWD**。新远程工作区与原有本地工作区各自保存视图。

实际链路：本地浏览器 → 本地 PatchVis 同源代理（8003）→ SSH 隧道（18011）→ server211 PatchVis（127.0.0.1:18011）→ 远端 SVS。目录浏览、工作区创建和视图保存由所选 server211 服务执行，图像按需读取图块；无需复制整张切片。

当前本地客户端和隧道由预览配置 `patchvis-server211-client` 一并启动，只占用一个预览服务名额。配置使用 `--existing-service`，仅连接预先运行的后端，不执行远程 shell 启停。远端 API 独立运行在 GNU screen 中，关闭本地预览会断开本地浏览连接，远端服务继续运行。

停止当前预览后，可在本机项目根目录用自己的终端重新启动客户端与隧道，保持终端运行：

```bash
.venv/Scripts/python.exe -I scripts/remote_slide_tunnel.py --config .patchvis-remote/server211/deployment.json --client --existing-service
```

不加 `--client` 时仅建立隧道，可配合已运行的本地客户端使用。不要同时启动两个监听同一端口的入口，或让两个 API 打开同一个本地 data-dir。

## 允许目录配置文件

2026-11-14 已将后端启动切换为配置文件模式。授权列表位于 `/root/PatchVis-slide-test-20261112_105027/control/allowed-roots.json`，当前 `allowed_roots` 为 `["/root/LungWSI"]`。后端进程只传 `--config` 和该文件名，不再传 `--allow-root` 或数据根目录。`control/service.json` 只保留 `config_file` 引用，不再展开授权列表。

手工修改JSON后重启所属后端生效；管理员接口若启用，会原子回写同一个文件并即时生效。文件模式不会被SQLite中的旧授权覆盖。实际进程参数、接口来源file、CPTAC目录与图块200及数据库完整性已检查，286项后端回归通过。配置示例与详细规则见 [允许目录管理](allowed-directories.md)。

## CLWD 全目录浏览

2026-11-12 已通过服务器现有来源的发现接口登记 `/root/LungWSI/CLWD` 下全部 **408 张 SVS**，并在本地来源列表中确认 **408 个不重复文件名**。目录内的 CSV 未作为图像登记。SVS 原件合计 1,277,352,670,383 字节（约 1.28 TB），保留原处，打开切片时按需读取图块。

- 远端发现：408/408，缺失 0、错误 0。
- 本地列表：408/408，已同步至原有 `server211 · CLWD` 来源。
- 新增浏览抽查：`WSI-100.svs` 的实际图像及 40× 显示、切换到 `WSI-408.svs` 的实际图像均正常；最终控制台和网络检查无错误。
- Patch 数量仍为 0。408 张均完成 OpenSlide 元数据登记；图像显示采用抽查，未逐张解码所有图块。

证据为 [全目录登记清单](../reports/remote-slide-clwd-index.json)、[本地浏览检查](../reports/remote-slide-clwd-browser.json) 和 [WSI-408 浏览截图](../reports/remote-slide-clwd-all.jpg)。

发现任务 `server211_clwd_discovery_20261112_114502` 已在 screen 中完成，退出码 0。远端记录前缀为部署目录下的 `logs/clwd-discovery-20261112_114502`，对应 `.stdout.log`、`.stderr.log`、`.status.json` 及 `.json` 清单。

2026-11-13 的新流程中，选择 server211 的 **CLWD** 目录工作区后，创建时自动扫描；以后新增文件点击 **重新扫描** 即可。扫描仍只登记引用，不复制原件。全局提供方资源在本次新建目录来源后仍为 408 个，全部文件名、资源 ID、内容版本与原登记清单一致。

若继续使用旧的本地只读来源，仍需先在服务器发现新增资源，再在本地来源执行 **发现资源** 同步；此两步仅用于旧入口。

## 服务器与路径

| 项目 | 当前值 |
|---|---|
| SSH 别名 | `server211`，连接参数由本机 SSH 配置解析 |
| 部署目录 | `/root/PatchVis-slide-test-20261112_105027` |
| 运行源码与构建前端 | 部署目录下的 `repo/` |
| 独立 Python | 部署目录下的 `.venv/bin/python`，Python 3.11.3 |
| 远端 API | `127.0.0.1:18011`，仅监听回环地址 |
| API screen | `server211_patchvis_20261112_105027` |
| 实际工作区数据目录 | `/var/lib/patchvis/server211-slide-test-20261112_105027` |
| 数据目录入口 | 部署目录下的 `state` 符号链接，指向实际本地磁盘目录 |
| 迁移前数据库备份 | 部署目录下的 `state-nfs-backup/` |
| 远端原始切片 | `/root/LungWSI/CLWD/WSI-1.svs` |
| 本地客户端 | `http://127.0.0.1:8003` |
| 本地隧道入口 | `http://127.0.0.1:18011` |
| 本地客户端数据 | `.patchvis-remote/server211/client-data/` |
| 本地启动配置 | `.patchvis-remote/server211/deployment.json` |

源码和日志位于用户指定的 `/root/PatchVis-slide-test-20261112_105027`，没有保留在 `/root/code/` 下。服务器无需 Node；前端在本机构建后随源码归档上传。

## 本轮发现并解决的 NFS 问题

服务器 `/root` 的文件系统为 **NFS4**。最初将 SQLite WAL 工作区放在部署目录的 `state/`，出现健康检查正常、资源/元数据/DZI 请求卡住并触发 30 秒超时的情况。SQLite WAL 数据库不能放在网络共享盘。

已停止本次服务，用 SQLite backup API 将数据库备份到服务器本地磁盘 `/var/lib/patchvis/server211-slide-test-20261112_105027`，执行 `PRAGMA integrity_check` 返回 `ok`，保留原数据库目录，并通过 `state` 符号链接保持部署入口一致。服务身份、已登记资源和本地来源连接均保留。

迁移后，服务器内部 loopback 并行检查结果：

| 请求 | HTTP | 耗时 |
|---|---:|---:|
| 健康检查 | 200 | 0.042 s |
| 资源列表 | 200 | 0.027 s |
| 切片元数据 | 200 | 0.040 s |
| DZI | 200 | 0.040 s |

这些时间只表示服务器内部请求，不是跨网浏览器加载性能。切片原件仍在原来的 NFS 数据目录；迁移的是工作区数据库及其缓存位置。

## 实际测试切片与环境

- 文件：`WSI-1.svs`，1,971,303,612 字节。
- OpenSlide 格式识别：Aperio。
- Level 0：185472 × 126336 像素。
- 原生层级：8 个，下采样为 1、2、4、8、16、32、64、128。
- 原始倍率：文件元数据记录 80×；MPP X/Y 为 0.103832。未从 MPP 推断倍率。
- Linux 服务：Python 3.11.3、OpenSlide 4.0.1、openslide-python 1.4.7、openslide-bin 4.0.1.2、Pillow 12.3.0、FastAPI 0.162.5、Pydantic 2.14.3。完整运行依赖保存在远端 `logs/requirements.runtime.txt`。

## 首轮单张切片的浏览器验收

以下是扩展全目录前，对 `WSI-1.svs` 通过真实本地工作区、真实 SSH 隧道与 server211 服务完成的详细检查；后续全目录登记与新增切片抽查结果见前面的 CLWD 全目录浏览说明：

| 检查 | 结果 |
|---|---|
| 远程来源发现 | 仅一张已登记 slide，名称正确 |
| 全图显示与适应窗口 | 真实组织内容可见，`data-ready=true` |
| 40× 快捷放大 | 显示值约 40，清晰图块绘出 |
| 平移 | 通过 OSD 右方向键；保存视区 x 从 0.49346532091097306 变为 0.49389665286404416 |
| 页面刷新恢复 | 同一切片、40× 和视区坐标恢复 |
| 清空当前视图 | 显示空白提示，保留 slide 引用与视区 |
| 清空后刷新 | 仍保持空白，`paused=true` |
| 重新加载 | 恢复图像、40× 和原视区，`paused=false` |
| Patch 数量 | 查询结果为 0 |
| 最终控制台与网络检查 | 无控制台错误、无失败请求 |
| 服务器前端 | `/` 返回 HTML 200，包含 PatchVis |
| 提供方认证 | 不带令牌请求 `/api/v1/resources` 返回 401 |

最后一次重新加载后的页面记录：DZI 1 次、图块 145 次，146 个图像请求的状态均为 200，编码响应体合计 2,837,497 字节。此为当前页面的资源记录，不代表整个测试期间的总流量或性能基准。

证据：

- [远程来源与资源引用](../reports/remote-slide-server211.json)
- [远端部署、SQLite 迁移及接口检查](../reports/remote-slide-server211-deployment.json)
- [浏览器验收摘要](../reports/remote-slide-server211-browser.json)
- [全图截图](../reports/remote-slide-server211-overview.jpg)
- [40× 截图](../reports/remote-slide-server211-40x.jpg)

验收使用 1440×1000 CSS 视口；预览工具输出的截图经过缩放。未以截图进行定量像素或颜色校验。

## 服务管理与日志

查看 screen：

```bash
ssh server211 'screen -ls'
```

重新连接远端服务会话：

```bash
ssh -t server211 'screen -r server211_patchvis_20261112_105027'
```

按 `Ctrl+a`，再按 `d`，可分离并保持服务运行。服务 stdout/stderr 分别写入部署目录下的 `logs/service.stdout.log`、`logs/service.stderr.log`。`logs/service.status.json` 记录本次进程的运行状态、PID，以及结束时的实际退出码和时间。

查看错误日志：

```bash
ssh server211 'tail -n 80 /root/PatchVis-slide-test-20261112_105027/logs/service.stderr.log'
```

安装任务 screen 为 `server211_patchvis_setup_20261112_105027`，已正常完成，退出码 0。安装记录为 `logs/setup.stdout.log`、`logs/setup.stderr.log`、`logs/setup.status.json`。SQLite 迁移记录为 `logs/state-migration.json`。

访问令牌由服务器生成，保存在部署目录下的 `secrets/api-token.txt`（目录 0700、文件 0600）；本地 PatchVis 来源配置按应用约定保存连接凭据。启动 JSON、文档、截图和验收报告均不包含令牌；没有另存本地令牌文本文件。`.patchvis-remote/` 已加入 `.gitignore`。

## 验收边界

本轮验证 CLWD 的 408 张 SVS 元数据登记，以及 WSI-1、WSI-100、WSI-408 的实际浏览；WSI-1 另外完成了视图恢复等详细控制检查。未逐张解码全部图块，未执行 patch 导入/取图、其他数据集批量发现、公网 HTTPS/反向代理、多用户并发或负载测试。平移通过键盘交互检查，未单独自动化验证鼠标拖动与滚轮。该服务是单进程测试部署，未配置开机自启。
