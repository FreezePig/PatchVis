# 服务选择与目录工作区

本文记录 2026-11-13 版本的操作与验收。当前目录工作区创建后登记直属 WSI，由坐标工作台读取根目录的批量清单，视口保存在页面内存。 [当前操作说明](patch-mode-operation-logic.md) · [当前架构](architecture.md)

2026-11-13 已完成服务选择、必选目录的新建工作区和后台切片发现，并通过本地与 server211 实际运行验收。server211 已更新至新版后端，`CLWD` 工作区自动识别 408/408 张 SVS、失败 0，实际图像显示和跨服务切换恢复均正常。

## 使用顺序

1. 点击右上角的服务名称，选择“本地”或已经运行的远程 PatchVis 服务。远程服务支持填写显示名称、地址和令牌；旧远程资源来源自动加入可选列表。
2. 从左上角工作区下拉菜单第一项选择“新建工作区”。填写名称，并在目录浏览器中选择该服务允许访问的工作目录。仅填写名称不能创建。
3. 创建成功后进入 Slide mode，后台递归识别 SVS、TIFF/TIF、NDPI、MRXS、SCN 候选文件。实际是否可读取以原生解码结果为准；已验证 SVS 和 generic tiled pyramidal TIFF，不能据扩展名承诺任意 TIFF 可用。
4. 扫描状态和文件错误显示在左侧，切片列表随注册结果更新。点击文件即可浏览。后续新增文件点击“重新扫描”。

所选服务保存工作区、图像引用和视图。目录浏览只显示该后端 `--allow-root` 许可范围；选择远程服务不会读取本机目录。切换服务使用各自的工作区列表、查询缓存和未保存视图队列。原件留在目录中，不复制或自动切块，不将 PNG/JPEG 自动登记为切片。

旧的名称工作区和只读远程资源来源仍可打开。旧版后端不能创建远程目录工作区，服务选择窗体会提示升级并保留当前服务和工作区。

## 本地运行验收

入口：<http://127.0.0.1:8003>。工作区：`本地 · 目录切片验收 2026-11-13`。

| 检查 | 实际结果 |
|---|---|
| 服务显示 | 右上角为“本地 已连接”，点击可选择服务 |
| 旧连接迁移 | server211 自动出现在列表，不需重新填写令牌 |
| 名称必填、目录必选 | 仅名称时创建按钮禁用；已验证目录后允许创建 |
| 自动扫描 | 3 个切片候选，2 个登记成功，1 个损坏 TIFF 报错 |
| SVS | 官方 Aperio CMU-1-Small-Region.svs，2220×2967，OpenSlide 原生解码，画布实际绘出 |
| TIFF | 960×720，原生下采样 1 / 3.2 / 8，generic-tiff，画布实际绘出 |
| 非切片文件 | PNG 未登记，patch 数量保持 0 |
| 刷新恢复 | 本地服务、目录工作区、Slide mode 和已选 SVS 恢复 |
| 手机布局 | 390×844、移动 UA；服务名可见，页面无水平溢出 |
| 旧远程来源 | 仍有 408 个资源；SSH 隧道和原有浏览接口可用 |
| 不兼容服务处理 | 升级前的旧 API 提示升级并保持当前工作区；现已升级并通过远程验收 |

证据：[结构化结果](../reports/directory-workspaces-verification.json)、[SVS 实际显示](../reports/directory-workspace-svs.jpg)、[TIFF 实际显示](../reports/directory-workspace-tiff.jpg)、[移动布局](../reports/directory-workspace-mobile.jpg)。图像是界面验收截图，不是定量图像质量或性能测量。

最终前端：84 项测试通过，TypeScript 和 Vite 构建通过。后端全量回归为 240 通过、1 跳过；末次身份校验补丁后，相关代理/连接器测试 63 通过，Ruff 通过。跳过项为 Windows 无权限创建符号链接；Windows junction 越界测试已通过。跨服务迟到保存、断线队列恢复和代理写入前服务身份检查均有回归覆盖。已同步浏览器用例的服务检查地址和状态按钮选择器，19 个 Playwright 用例加载通过；完整套件未在此次运行。

## server211 部署与验收

打开 <http://127.0.0.1:8003>，右上角选择 **server211**，工作区选择 **CLWD**。其工作目录是 `/root/LungWSI/CLWD`，已自动识别全部 408 张 SVS。展开数据来源即可选择任意已登记切片；新增文件用“重新扫描”识别。

| 检查 | 实际结果 |
|---|---|
| 远程目录浏览 | 只显示 server211 允许的 CLWD 根目录，路径为 `/root/LungWSI/CLWD` |
| 创建工作区 | 界面填写名称 CLWD、选择目录后在远端创建 |
| 工作区归属 | `service-7188c66eb7184bef8ce83ea5a7614542`，保留原服务身份 |
| 工作区 ID | `workspace-342b0052d9874406949699d8d4e9e86c` |
| 后台自动识别 | completed，processed=408，registered=408，failed=0 |
| 列表 | 界面、工作区 API 均为 408 个不重复文件 |
| 实际显示 | WSI-300.svs，155904×139776，8 层，OpenSlide Aperio，画布已绘出 |
| 图像代理 | metadata、DZI、JPEG 图块均通过所选 server211 的代理路径读取 |
| 视图保存 | slide 引用和视区写入 server211 工作区 |
| 服务切换 | 本地恢复本地目录工作区与 CMU SVS；切回 server211 恢复 CLWD 与 WSI-300，各自列表独立 |
| 刷新恢复 | server211、CLWD、Slide mode、WSI-300 均恢复 |
| 原有资源兼容 | 提供方全局资源仍为 408；全部文件名、ID、内容版本与原登记清单一致 |
| Patch 数量 | 0，扫描未创建 patch |
| 数据库 | SQLite integrity_check=ok，状态仍位于服务器本地磁盘 |

证据：[远程工作区完整页面](../reports/directory-workspace-server211-ready.jpg)、[实际图像截图](../reports/directory-workspace-server211-WSI300.jpg) 与 [完整结构化验收结果](../reports/directory-workspaces-verification.json)。

身份比较使用按文件名排序的 `(relative_locator, slide_id, content_version)` JSON 数组；更新前后 SHA-256 均为 `c3739e29e2e7c547bbc0eeddc823cda42e883f6966776b4a7ba315f488440bfe`。图像显示采用抽查，没有逐张读取所有图块；远程目录只有 SVS，TIFF 实际解码由前面的本地测试覆盖。

本轮部署包：`.patchvis-remote/server211/directory-workspaces-20261113_085204.tar.gz`，232282 字节，30 个运行文件，SHA-256 为 `2fc97e0e6613c930cd6f0a8927cc8fe0cd1bd176841a3cbf4d648572ec0ca038`。上传包已核对，安装脚本已执行，后端在 2026-11-13 09:42:25 UTC 启动。无需重新输入已有连接令牌。

备份保留在 `/root/PatchVis-slide-test-20261112_105027/` 下：

- 旧源码：`repo-before-directory-workspaces-20261113_085204/`。
- SQLite 元数据：`logs/directory-workspaces-20261113_085204.sqlite3.backup`，完整性检查通过。
- 部署记录：`logs/directory-workspaces-20261113_085204.json`。

## 目录浏览范围与 CPTAC

2026-11-13 按用户“当前暂时开放LungWSI”的确认，将 server211 的可浏览范围设为 `/root/LungWSI` 及其子目录，已重启生效。用户指定的 `/root/LungWSI/CPTAC/PKG - CPTAC-LSCC_v10/LSCC` 返回 HTTP 200；此前 `root_not_allowed` 是只开放 CLWD 的配置造成的，与路径中的空格无关。

新建工作区时，右上角先选择 server211，再通过目录列表依次点击 **LungWSI → CPTAC → PKG - CPTAC-LSCC_v10 → LSCC → 选择此目录**。已实际验证这一路径逐层可进入、目标目录可选择，手动路径输入保持折叠。范围外的 `/root` 仍返回 403，原 CLWD 工作区仍位于开放范围内。

相关 3 个目录选择测试和生产构建通过；本次配置变更通过实际 API 和界面验证，未重复运行完整测试。记录与截图见 [目录选择检查](../reports/directory-picker-roots-verification.json) 和 [LSCC 目录选择](../reports/directory-picker-lungwsi-lscc.jpg)。

原配置与启动脚本备份在 `/root/PatchVis-slide-test-20261112_105027/control/directory-roots-backup-20261113_122236/`。远端启动参数为 `--allow-root /root/LungWSI`；本地部署记录也已同步。此次只开放目录浏览，验证中未新建 LSCC 工作区或启动其批量扫描。

状态目录仍为 `/var/lib/patchvis/server211-slide-test-20261112_105027`，没有将 WAL 数据库迁回 NFS。远端 API 在 screen `server211_patchvis_20261112_105027` 运行；stdout、stderr 和状态分别为部署目录下的 `logs/service.stdout.log`、`logs/service.stderr.log`、`logs/service.status.json`。客户端预览配置已恢复 `--existing-service`，日常启动只连接现有后端。管理命令见 [远程部署记录](remote-slide-server211.md)。
