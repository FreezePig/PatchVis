# server211 Patch mode 部署记录

## 2026-11-26 坐标集合管理后端

server211 的 PatchVis 后端已更新。服务通过 `127.0.0.1:18011` 提供集合删除接口，本地客户端入口为 <http://127.0.0.1:8003/>。

| 项目 | 结果 |
| --- | --- |
| 服务 screen | `server211_patchmode_20261126_030631`，启动时标识为 `26579.server211_patchmode_20261126_030631`。 |
| 切换任务 | `server211_backend_cutover_20261126_030631` 于 03:06:34 UTC 完成，退出码 0。 |
| 运行源码 | `/root/PatchVis-PatchMode/repo/backend/patchvis`，38 个 Python 源文件均与本地一致。 |
| 回滚包 | `/root/PatchVis-PatchMode/backend.previous-20261126_030631`。 |
| 数据验收 | 本地同源代理返回原服务身份。切换前后 4 个工作区、4 个坐标集合和 146,580 条活动坐标一致。 |
| 能力验收 | `/api/v1/service` 返回 `coordinate_collection_delete: true`，新版 OpenAPI 注册了集合删除路由。使用隔离数据库验证了删除目标集合及保留源文件。 |
| 前端 | 远端构建入口与切换前校验一致。界面由本地前端提供。 |

切换日志和退出状态位于 `/root/PatchVis-PatchMode/logs/backend-cutover-20261126_030631.stdout.log`、`backend-cutover-20261126_030631.stderr.log` 和 `backend-cutover-20261126_030631.status.json`。常驻服务继续使用 `logs/service.stdout.log`、`logs/service.stderr.log` 和 `logs/service.status.json`。

```powershell
ssh -t server211 'screen -r server211_patchmode_20261126_030631'
```

## 2026-11-24 原生层切分版本

PatchVis 已在 `server211` 的 `/root/PatchVis-PatchMode` 完成更新。当前源码和配套前端位于 `repo/`，后端继续通过 `127.0.0.1:18011` 提供服务。

| 项目 | 本次结果 |
| --- | --- |
| 服务 screen | `server211_patchmode_20261124_100943`，启动时标识为 `115587.server211_patchmode_20261124_100943`。 |
| 启动时间 | 2026-11-24 10:29:00 UTC，启动时监督进程 PID `115588`，后端 PID `115589`。 |
| 安装预检 | `server211_patchmode_prepare_20261124_100943` 已完成，实际退出码 0。OpenCV `4.13.0.92` 已安装，依赖检查和合成细化测试通过。 |
| 允许目录 | 启动时读取服务器上的 `control/allowed-roots.json`，接口返回与文件一致的 2 个根目录。 |
| 状态与鉴权 | 服务身份和原有凭据可用。SQLite `quick_check=ok`，保留 4 个工作区和 1 个坐标集合。 |
| 新能力 | `/api/v1/service` 返回 `native_coordinate_split: true`。真实 WSI 的 8 个原生层、DZI 和 JPEG 图块已验收。本地客户端代理也已通过检查。 |
| 发布包 | 44 个文件和已部署内容逐一核对。SHA-256 为 `aab7aea69521124613f350d091ab89b0ef3bf38d59dd77e9e98ac381de1c2943`。切换前的源码保存在 `repo.previous-20261124_100943/`。 |

安装日志位于 `logs/upgrade-20261124_100943-prepare.stdout.log`、`logs/upgrade-20261124_100943-prepare.stderr.log` 和 `logs/upgrade-20261124_100943-prepare.status.json`。当前服务使用 `logs/service.stdout.log`、`logs/service.stderr.log` 和 `logs/service.status.json`。本地连接记录的 screen 名已更新。临时发布文件已清理，验收用的本地客户端和隧道已关闭。

远端 `control/runtime-requirements.txt` 和本地控制副本均已记录 `opencv-python-headless==4.13.0.92`，与运行环境一致。更新后已通过运行依赖检查。

查看当前后端日志：

```powershell
ssh server211 'tail -n 80 /root/PatchVis-PatchMode/logs/service.stderr.log'
```

连接当前服务 screen：

```powershell
ssh -t server211 'screen -r server211_patchmode_20261124_100943'
```

按 `Ctrl+a`，再按 `d` 可分离并保持后端运行。

## 2026-11-23 首次部署记录

以下记录保留首次 Patch mode 部署的环境与验收结果。更早的部署见 [2026-11-12–14 的 Slide 部署记录](remote-slide-server211.md)。

### 当时的运行位置

| 项目 | 当前值 |
| --- | --- |
| SSH 别名 | `server211`；连接参数和主机密钥校验由本机 SSH 配置管理。 |
| 部署根目录 | `/root/PatchVis-PatchMode` |
| 后端源码与前端构建 | `/root/PatchVis-PatchMode/repo` |
| 独立 Python 环境 | `/root/PatchVis-PatchMode/.venv`，Python 3.11.3。 |
| 后端监听 | `127.0.0.1:18011`，需 API 凭据。 |
| 服务 screen | `server211_patchmode_20261123_090520`；本次 screen 标识为 `70980.server211_patchmode_20261123_090520`。 |
| 监督进程 / 后端进程 | 本次启动 PID 为 `70981` / `70982`；后续以 `logs/service.status.json` 为准。 |
| 服务启动时间 | 2026-11-23 09:10:21 UTC。 |
| 持久化数据 | `/var/lib/patchvis/server211-slide-test-20261112_105027`；继续使用原本位于服务器本地磁盘的数据。 |
| 允许浏览的根目录 | `/root/LungWSI`，来源为配置文件。 |
| 本地客户端 | <http://127.0.0.1:8003> |
| 本地 SSH 隧道入口 | `127.0.0.1:18011` → server211 的 `127.0.0.1:18011`。 |

`/root` 为 NFS4，因此代码和虚拟环境位于用户指定的新目录，SQLite WAL 状态继续使用 `/var/lib/patchvis/` 下的现有目录。既有 4 个工作区和服务身份均保留；没有将数据库复制回 NFS。

服务独立于 SSH 连接运行。本次使用 GNU screen 常驻，未配置主机开机自启。

## 代码、安装和凭据

本次上传的是当前本地源码及新构建的前端，发布包共 44 个文件、283071 字节。上传后核对了 SHA-256、ZIP 完整性和全部解包文件内容；安装采用 editable 模式，保证默认前端路径指向发布目录中的 `frontend/dist`。服务器无需 Node。

安装 screen 为 `server211_patchmode_setup_20261123_090520`，已于 2026-11-23 09:08:29 UTC 完成并退出，退出码 **0**。`pip check` 返回 `No broken requirements found.`，安装 stderr 为空，OpenSlide 原生库和新版坐标路由导入成功。

实际运行版本：

| 依赖 | 版本 |
| --- | --- |
| PatchVis | 0.1.0 |
| Python | 3.11.3 |
| FastAPI / Uvicorn | 0.162.2 / 0.54.0 |
| Pydantic | 2.14.3 |
| Pillow | 12.3.0 |
| OpenSlide 原生库 | 4.0.1 |
| openslide-python / openslide-bin | 1.4.7 / 4.0.1.2 |
| h5py / NumPy | 3.16.0 / 2.4.6 |
| httpx / portalocker | 0.28.1 / 3.2.0 |

完整环境记录保存在远端 `logs/environment.json` 和 `logs/requirements.runtime.txt`。运行依赖的固定版本见 [runtime-requirements.txt](../.patchvis-remote/server211-patchmode/control/runtime-requirements.txt)。

服务名称为 `server211`。API 凭据按用户明确授权复用既有连接凭据，经 SSH 私下传输，存于远端 `secrets/api-token.txt`；已核对文件权限 `0600`、父目录权限 `0700`。凭据未打印，未写入本地部署 JSON、源码包或本报告。允许目录文件为 `control/allowed-roots.json`；本次未配置单独的管理员凭据，管理接口未启用。

## 本次远端验收

| 检查 | 实际结果 |
| --- | --- |
| 进程与监听 | screen、监督进程及后端进程运行；`ss` 确认仅监听 `127.0.0.1:18011`。 |
| 健康与身份 | `/api/v1/health` 返回 200 / `ok`；服务身份与部署前及本地保存的连接一致。 |
| 鉴权 | 无凭据访问 `/api/v1/service` 返回 401；携带现有凭据返回 200。 |
| 新版能力 | `/api/v1/service` 返回 `coordinate_collections: true`。 |
| 工作区保留 | 原有 4 个工作区均保留；所有工作区的坐标集合列表接口均返回 200。 |
| 新坐标文件浏览 | CLWD 列出 408 个文件，CPTAC-LSCC 列出 1083 个文件；接口返回 200。 |
| 前端静态文件 | `index.html` 和全部 3 个构建资源均返回 200，响应字节与远端发布文件完全一致。 |
| 真实 WSI | `WSI-300.svs` 元数据、DZI 和 JPEG 瓦片接口均返回 200；level-0 为 155904 × 139776。 |
| JPEG 解码 | 远端独立解码 level 12、column 4、row 4 的瓦片，尺寸 256 × 256，48617 字节。 |
| 本地客户端链路 | 本地客户端 8003 → 同源代理 → SSH 隧道 → 远端服务；服务、坐标集合、文件列表接口均返回 200，服务身份匹配。 |
| 客户端页面 | 已选择保存的 `server211` 连接和 CLWD 工作区，页面显示已连接、新工作台及真实 WSI 元数据；DZI / 瓦片代理请求成功。 |
| 日志 | 检查时后端错误日志无异常匹配，浏览器控制台无错误。 |

部署的前端资源为 `index-B8PPn19C.css`、`CoordinateCanvas-CnQ_7L-x.js`、`index-B_9UApYh.js`。PatchVis 的包版本仍为 0.1.0，因此本次还通过新能力、新路由和实际构建资源确认更新内容。

浏览器启动最初出现过客户端尚未监听时的连接拒绝，以及切换服务时被取消的资源请求；后续对应请求已成功。内置预览未启用时页面最初为零尺寸、动画绘制受限，截图仅捕获部分瓦片，加载提示未完成，因此本轮未据截图断言全视区已完整绘制或帧率通过。图块接口与解码已在远端独立验证，客户端代理请求也已验证。

本地 Windows 客户端日志另出现过 `asyncio._call_connection_lost` 中的 `ConnectionResetError: [WinError 10054]` 回调异常。之后通过浏览器复查服务和坐标集合接口仍均返回 200，远端 Linux 服务健康且错误日志无异常。本轮未消除该本地客户端日志现象。

本次没有在生产工作区创建临时集合，没有对生产坐标执行切分、编辑或导出，没有复制整张 WSI，没有运行 PathoDynamics 流水线。此前的本地回归为后端 412 passed / 2 skipped、前端 120 tests passed，详情见 [实现验收记录](patch-mode-redesign-acceptance.md)；本次未在生产环境重复这些完整测试。

## 访问和日志

本地客户端和 SSH 隧道当前保留运行。打开 <http://127.0.0.1:8003>，右上角选择 **server211**，再选择 **CLWD** 或 **CPTAC-LSCC**。旧的无目录验收工作区仍留在数据库，新工作台仅列出可用的目录工作区。

本地连接记录 [deployment.json](../.patchvis-remote/server211/deployment.json) 已更新为新部署目录和实际 screen 名；原有端口、客户端数据目录、服务身份和私有连接凭据保留。现有预览配置仍为 `patchvis-server211-client`。

若以后本地客户端已关闭，在项目根目录启动现有后端的连接入口：

```powershell
.\.venv\Scripts\python.exe -I .\scripts\remote_slide_tunnel.py --config .\.patchvis-remote\server211\deployment.json --client --existing-service
```

该入口仅建立隧道和启动本地客户端；关闭它会断开本地访问，远端服务继续运行。不要与已运行的同端口客户端重复启动。

远端操作日志和状态：

| 路径（相对 `/root/PatchVis-PatchMode`） | 用途 |
| --- | --- |
| `logs/setup.stdout.log` / `logs/setup.stderr.log` | 安装 stdout / stderr。 |
| `logs/setup.status.json` | 安装开始、完成时间、PID 和实际退出码。 |
| `logs/service.stdout.log` / `logs/service.stderr.log` | 后端 stdout / stderr。 |
| `logs/service.status.json` | 当前监督进程和后端 PID；服务结束时写入退出码、完成时间。 |
| `logs/environment.json` / `logs/requirements.runtime.txt` | 实际运行依赖。 |

查看 screen：

```powershell
ssh server211 'screen -ls'
```

查看后端日志：

```powershell
ssh server211 'tail -n 80 /root/PatchVis-PatchMode/logs/service.stderr.log'
```

重新连接服务 screen：

```powershell
ssh -t server211 'screen -r server211_patchmode_20261123_090520'
```

连接后按 `Ctrl+a`，再按 `d`，可分离并保持服务运行。需要停止时，先核对 `service.status.json` 和实际进程，再向监督进程发送 SIGTERM；监督脚本会转发给后端并记录结束状态。

## 操作材料与清理

保留的本地控制材料位于 `.patchvis-remote/server211-patchmode/control/`，远端副本位于 `/root/PatchVis-PatchMode/control/`。控制脚本、配置、运行环境、凭据、操作日志和状态均为后续运行所需文件。

本轮已清理并复查：

- 本地 `.patchvis-remote/server211-patchmode/patchvis-release.zip`。
- 远端 `/root/PatchVis-PatchMode/patchvis-release.zip`。
- 本地客户端导入新坐标模块生成的 7 个 `.pyc`：`application/__pycache__/` 下的 `coordinates`、`coordinate_export`、`coordinate_files`、`coordinate_h5`、`coordinate_store`、`coordinate_tissue`，以及 `api/__pycache__/coordinate_routes`，均为 CPython 3.11 字节码。
- 安装日志中记录的 `/tmp/pip-ephem-wheel-cache-bc8fts9h` 已由 pip 自动清理，检查时不存在。
- 新部署源码无 `.pyc` 残留，安装和服务状态无 `.tmp` 残留；未生成单独的校验和文件，无需 `.temp-delete/` 回退。

原有客户端数据库、缓存、工作区、WSI 数据和旧归档保留。用户此前准备手动删除的旧部署目录不属于本次清理范围。
