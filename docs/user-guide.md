# PatchVis 使用指南

WSI 坐标浏览与编辑工作台。前端使用 React、TypeScript、Vite、OpenSeadragon，后端使用 FastAPI、OpenSlide、SQLite。工作区归当前选择的本地或远程服务所有，文件浏览与执行发生在该服务上。

## 项目导航

| 内容 | 文档 |
|---|---|
| 运行架构、数据流与源码入口 | [核心架构与代码结构](architecture.md) |
| 界面操作和输入格式 | [操作说明](patch-mode-operation-logic.md) · [工作区清单](patch-workspace-format.md) · [H5 契约](pathodynamics-coordinate-input.md) · [输入示例](../examples/README.md) |
| HTTP 接口、目录授权和部署 | [接口契约](api-contract.md) · [OpenAPI](openapi.json) · [允许目录](allowed-directories.md) · [远程部署记录](server211-patchmode-deployment.md) |
| 验证和审查 | [测试入口](testing.md) · [改造验收](patch-mode-redesign-acceptance.md) · [静态代码审查](code-review.md) |

## 当前工作流

先看右上角显示的来源。点击「切换来源」可选择本机或已连接的服务器。通过服务器域名或非回环 IP 直接访问网页时，内建来源显示「当前服务器」及网页主机名，读取该服务器的目录。空白页中央的「打开文件」「打开工作区」在进入工作台后移至顶栏。在应用内浏览目录时也能切换来源，切换后需要在新来源重新选择。

在顶栏切换「图块模式」与「切片模式」。两种模式共用画布标题旁的缩放和「适应全片」。操作进度、通知和错误浮在图像上方。侧栏可拖动调宽或点击分隔线收起，窄屏用文字按钮展开。布局与交互约定见[坐标工作台设计](../frontend/DESIGN.md)。

- **打开文件**　只选一张 WSI 进入切片模式。同时选一个或多个坐标 H5 进入图块模式，无需 JSON。直接读取 PathoDynamics 原始 H5，保留 UID、稀疏 ID、源行、MPP、输出尺寸与已取整窗口。
- **打开工作区**　选择已有目录。没有清单时显示直属 WSI 列表。有清单时自动批量读取。根目录 `patchvis.json` 仅需 `wsi_dir`、`h5_dir`，可加 `pairs`。默认不递归，按明确的 stem 规则配对；原始 `mpp_*.h5` 可用 pairs 精确关联。
- **空间画布**：WSI 平移、缩放、适应全片、小地图与全部活动坐标。筛选命中直接进入同一个选中集合，支持 Ctrl/Cmd、Shift、框选、全选/反选与键盘导航。
- 在**编辑栏**展开「图层显示」，可设置未选中 Patch 的可见性和透明度，并独立控制非 H5 背景。切到「Patch 详情」可以查看焦点图块原图、坐标、物理范围与只读字段。
- **增删与导出**：新增标准窗口、单删/批删、当前会话最多 20 步 Undo。草稿持久化，原件保留。默认导出 stage02 兼容 H5，支持浏览器下载或服务工作区另存，拒绝覆盖。
- 在**切片模式**选择 WSI 的原生金字塔层和 Patch 边长，可设置全片或矩形 ROI、步长或重叠率、组织比例阈值。后台使用双阶段 Otsu 与形态学估算组织比例，完成后进入图块模式。

`image_uid` 只作 H5 元数据，不与 WSI 文件名强配对。边界异常可告警跳过或保留处理；结构错误拒开。选择、筛选、图层与视口只存页面内存，不再向服务端自动保存 ViewState。

操作步骤见 [当前操作说明](patch-mode-operation-logic.md)，输入见 [工作区格式](patch-workspace-format.md)和 [H5 规范/下游边界](pathodynamics-coordinate-input.md)。

## 安装与启动

从项目根目录执行，首次安装需访问 Python/npm 包源：

```powershell
python scripts/bootstrap.py
```

启动本地后端：

```powershell
.venv/Scripts/python -m patchvis --port 8000
```

开发前端：

```powershell
npm --prefix frontend run dev
```

打开 <http://127.0.0.1:5173>。生产构建后，后端可直接提供页面：

```powershell
npm --prefix frontend run build
```

API 文档为 <http://127.0.0.1:8000/docs>。Linux/macOS 使用 `.venv/bin/python`。Windows/OpenSlide 安装细节参见 [锁定依赖](../requirements.lock.txt)和 [bootstrap 脚本](../scripts/bootstrap.py)。已有本地预览配置可在 `.claude/launch.json` 中查看。

## 接入数据

### 本机系统窗口

在支持系统选择窗口的 Windows 本机服务上，点击「打开文件」直接选一张 WSI，可同时选同一文件夹中的多个 H5。点击「打开工作区」直接选文件夹。取消后保留当前页面，可以再次点击。系统窗口无法打开时，改用下方目录列表或重试。

首次读取未开放的目录时，系统会显示授权范围并请求确认。选文件时授权范围为文件所在的文件夹。确认后，该服务的所有客户端都能浏览、读取该目录和全部子目录，并可另存 H5。临时授权在后端关闭时失效。详见[目录访问说明](allowed-directories.md)。

WSI 和 H5 分散在不同子目录时，点「打开文件」旁的「跨目录」进入列表。窄屏顶栏只显示下拉箭头。要调整异常坐标处理方式，也可从这里展开「H5 高级选项」，选好策略后点「从本机选择文件」。

### 在列表中点选文件或文件夹

远程数据请先在「切换来源」中选择服务器。首次连接可展开「连接远程服务」。服务器、受管服务和不支持系统窗口的本机服务都在应用内显示可访问的数据目录。只有一个目录时直接展示其内容。点文件夹名进入，点「上级目录」返回，点「数据目录」重新选择起点。看不到所需目录时先核对来源，受管服务请联系管理员。

- **打开文件**　点选一张 WSI，点「打开 WSI」。要同时查看坐标，勾选 H5 后点「打开坐标集」。切换子目录会保留选择，同一批文件须位于同一个允许访问的根目录下。
- **打开工作区**　列表只显示文件夹。点目标文件夹旁的「打开」，也可进入后点「打开此目录」。

旧版服务没有 `direct_open` 时，「打开文件」从当前工作区内选择。首次使用或点击「选择其他目录」后，进入目标文件夹，点「在此目录选文件」。服务会记住该目录，随后可在其中选文件。普通打开无需填写工作区名称或管理员令牌。

### 打开后的操作

- 单张打开只读取所选文件，跳过同目录的 `patchvis.json`。只打开 WSI 后切换到图块模式，需要手动选择要编辑的坐标集合。
- 打开目录会复用工作区，新目录自动命名。根目录有清单时自动批量读取，否则直接显示切片列表。深层文件可通过「打开文件」选取。识别失败时可在切片列表查看文件和原因。移动、新增或修复文件后，重新打开该目录可更新列表。
- 顶栏的工作区下拉列表只切换已打开的工作区。重名时查看路径区分。再次读取配对用「重读批量清单」，重新载入当前草稿用「刷新集合」。刷新保留页面内选择和视口。
- 同一来源和异常策略会复用草稿。切换跳过或保留异常行的策略时，会另建具名草稿。源文件变化时会保留已有草稿，另建有明确提示的新集合。

坐标工作台需要后端提供 `coordinate_collections`，原生层切分需要 `native_coordinate_split` 和 `opencv-python-headless`。

最小批量配置：

```json
{
  "wsi_dir": "slides/",
  "h5_dir": "coordinates/",
  "pairs": [
    { "wsi": "slides/A.svs", "h5": "coordinates/run-A/mpp_0p500.h5" }
  ]
}
```

清单中的所有路径相对工作区根。禁止绝对路径、`..`、越界符号链接和隐藏读取外部文件的 H5 存储。原始文件无需复制进 PatchVis 数据目录。

## 服务、认证与持久化

远程服务通过本地同源代理访问，工作区、草稿、另存文件属于所选服务。服务切换保留独立查询会话，核对持久 service_id。令牌通过服务选择窗体配置，不返回前端。非 loopback 部署需令牌及部署方提供的 HTTPS。 [历史远程部署说明](remote-slide-server211.md)

`.patchvis/workspace.sqlite3` 保存当前草稿与基础资源引用；图像缓存可重建。SQLite WAL 数据目录应位于本地磁盘，同一 data-dir 只由一个服务打开。Undo 与操作进度在内存中，服务重启后不保证恢复；已写入草稿保留。导出期间暂停该集合编辑。

新主界面已移除旧图库比较、独立图片/JSON/CSV 导入、位置修订/重取图、复杂任务中心和快照入口。保留的旧底层 API/样例不属于当前工作流；本次不迁移旧库、不清空用户数据库。

### 服务端图像缓存

服务启动时读取环境变量 `PATCHVIS_CACHE_MODE`，默认值为 `auto`。按启动时可用内存选择一档，各项按需增长。上限由同一服务的所有客户端共享。浏览器里的性能选项只调节本机查看器。

| 档位 | 自动选择条件 | OpenSlide 原生图块 | 编码图块内存 |
|---|---|---:|---:|
| `economy` 节省 | 不足 4 GiB 或无法检测 | 128 MiB | 32 MiB |
| `balanced` 均衡 | 4 GiB 至不足 10 GiB | 512 MiB | 96 MiB |
| `performance` 高性能 | 至少 10 GiB | 1,024 MiB | 192 MiB |

检测使用安装脚本提供的 psutil，Linux 还会参考标准挂载位置的 cgroup v1/v2 剩余配额。多个服务共享主机或容器时，可分别指定档位。调整服务端变量后需要重启该服务。

磁盘缓存独立设限，`PATCHVIS_DISK_CACHE_MIB` 接受 1 至 10240 的整数，默认 5120（5 GiB）。编码图块内存上限还受此值限制。后台写入会为数据盘预留约 1 GiB，空间不足或暂时无法检测时仅暂停持久化，已有图块仍能读取。降低磁盘上限后，重启会按容量淘汰较旧的缓存文件。

在 PowerShell 中，以下设置对从该窗口启动的服务生效。

```powershell
$env:PATCHVIS_CACHE_MODE = "balanced"
$env:PATCHVIS_DISK_CACHE_MIB = "5120"
.venv/Scripts/python -m patchvis --port 8000
```

## 验证

后端回归：

```powershell
.venv/Scripts/python -m pytest backend/tests
```

前端单元与交互测试：

```powershell
npm --prefix frontend run test
```

生产构建：

```powershell
npm --prefix frontend run build
```

坐标工作流采用 [合成夹具](../scripts/coordinate_fixture.py)。实际通过项、浏览器证据和验证范围见 [改造验收报告](patch-mode-redesign-acceptance.md)。仓库现有 Playwright 默认入口仍运行首版界面用例，当前坐标工作流的浏览器验收范围见 [测试说明](testing.md)。

初期的服务、性能与真实样本证据见 [首版验收](verification.md)、[Slide 加载优化](slide-loading-performance.md)和 [CPTAC 加载检查](cptac-loading-investigation.md)。这些记录引用的 `reports/` 文件为本地历史产物，Git 忽略该目录。依赖、构建结果、服务数据库、样本下载和本地归档也由 `.gitignore` 排除。

默认导出保持 stage02 datasets/dtype/属性与稳定 ID。接入完整 PathoDynamics 运行仍须登记新 coords_path、UID/MPP/count 与其任务/哈希信息；文件可读不等于既有运行完整性检查自动通过。
