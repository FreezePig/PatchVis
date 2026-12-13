# PatchVis 核心架构与代码结构

PatchVis 是全切片图像（WSI）和坐标 H5 的浏览编辑工作台。切片模式浏览 WSI，并可从全片或 ROI 生成坐标。图块模式在同一张 WSI 上浏览、筛选和编辑坐标集合，再按需导出 H5。

## 运行架构

```mermaid
flowchart LR
    UI[React 坐标工作台] --> API[本地 FastAPI]
    API -->|本地工作区| LOCAL[本地 Runtime]
    API -->|同源代理| REMOTE[远程 PatchVis Runtime]
    LOCAL --> DATA[工作区数据库与本地文件]
    REMOTE --> RDATA[远程工作区数据库与远程文件]
```

- 本地开发时，Vite 将 `/api` 转发到 `127.0.0.1:8000`。生产模式下，FastAPI 提供 `frontend/dist` 中的页面。后端入口是 [`patchvis.__main__`](../backend/patchvis/__main__.py)，它解析配置并启动 Uvicorn。
- 一个工作区由一个服务拥有。远程工作区的文件浏览、切分、草稿和另存都在远程服务执行。`ServiceShell` 为每个服务维护独立的 React Query 客户端。代理依据连接记录转发认证，写请求会核对远程 `service_id`。
- [`create_app`](../backend/patchvis/api/app.py) 装配路由、认证和静态资源。应用生命周期创建 [`Runtime`](../backend/patchvis/runtime.py)，由它组装 SQLite、工作区、图像读取、缓存、执行器和坐标管理器。每个 `data-dir` 由单个服务进程持有文件锁。

## 主要数据流

| 流程 | 关键步骤 |
|---|---|
| 选择输入 | 前端按当前服务的 `direct_open` 能力选择接口。支持直接打开时，由服务校验路径、复用或创建目录工作区，返回工作区和相对路径。本机服务提供 `native_picker` 时还可用系统选择框。远程浏览限于服务器允许目录。旧服务沿用目录工作区接口。 |
| 打开文件 | 一张 WSI 直接注册为切片资源。若同时选择 H5，则将所选文件的相对路径交给坐标集合接口。两条路径都跳过批量清单。 |
| 打开工作区 | `DirectoryWorkspaces` 在后台扫描根目录的直属 WSI。前端检查根目录，发现 `patchvis.json` 后调用坐标批量发现接口，否则展示切片列表。 |
| 配对与坐标草稿 | `CoordinateFiles` 处理工作区相对路径和显式配对或 stem 匹配。`CoordinateH5` 校验 H5 布局与物理属性，按策略标记或跳过越界行。`CoordinateManager` 复用同一输入与策略的草稿，或将新集合写入 `CoordinateStore`。 |
| 浏览与定位 | `CoordinateCanvas` 通过 OpenSeadragon 加载带版本的 DZI 与图块，并叠加坐标和遮罩。图像服务校验资源版本，复用编码缓存与 OpenSlide 句柄。焦点图按 H5 的 level-0 覆盖窗口和输出尺寸读取。 |
| 切分与编辑 | `CoordinateManager` 用原生层级、窗口、ROI 与步长生成候选坐标。`TissueEstimator` 利用概览 HSV 饱和度阈值、形态学和原生层细化估算组织比例。增删立即写入草稿，Undo 栈和操作进度保存在服务内存。 |
| H5 导出 | 从当前活动行建立导出快照，保留稳定 ID 与顺序。在临时文件写入并读回核对后，供浏览器下载或以独占方式另存。保留原 coarse H5 父行索引，显式选择父集合时按其快照行序重算。 |

资源身份由服务、来源、资源 ID 与 `content_version` 确定。坐标集合关联具体的 WSI 版本，坐标采用 level-0 左上角像素，`patch_id` 在 API 和前端以字符串表示以保留 int64 精度。SQLite 的 `coordinate_collections` 与 `coordinate_rows` 保存集合属性、行顺序和编辑结果。原始 WSI/H5 由用户目录提供。浏览器只持久记住服务和工作区选择，选中集合中的行、筛选条件、图层和视口随页面会话结束而清除。

## 代码导航

| 位置 | 职责 |
|---|---|
| [`backend/patchvis/api/`](../backend/patchvis/api/) | `app.py` 提供组件装配、图像与基础资源路由。`service_routes.py` 负责连接、代理和目录工作区。`coordinate_routes.py` 提供坐标集合、取图、编辑、切分及操作进度接口。 |
| [`backend/patchvis/application/`](../backend/patchvis/application/) | `directories.py` 管理目录发现。`coordinates.py` 编排当前坐标工作流。`coordinate_files.py`、`coordinate_h5.py`、`coordinate_store.py`、`coordinate_tissue.py` 和 `coordinate_export.py` 分别负责文件配对、H5 读取、草稿、组织估计和写出。 |
| [`backend/patchvis/domain/`](../backend/patchvis/domain/) | 资源引用、区域几何、采样与倍率、物理尺度校验。 |
| [`backend/patchvis/infrastructure/`](../backend/patchvis/infrastructure/) | 允许目录与资源版本校验，SQLite/WAL，远程服务连接，OpenSlide/Pillow 取图，内存/磁盘缓存和有界执行。 |
| [`frontend/src/main.tsx`](../frontend/src/main.tsx) 与 [`App.tsx`](../frontend/src/App.tsx) | 挂载 React 和查询客户端，进入 `ServiceShell` 与 `CoordinateWorkbench`。 |
| [`frontend/src/components/`](../frontend/src/components/) | 服务选择、目录入口、工作台、输入输出表单、画布、小地图和 Slide 控制。`CoordinateWorkbench` 管理当前集合、选择及操作轮询，`CoordinateCanvas` 负责视口、手势和绘制。 |
| [`frontend/src/api/`](../frontend/src/api/)、[`state/`](../frontend/src/state/) 与 [`rendering/`](../frontend/src/rendering/) | API 类型和访问、行筛选与统一选中态、坐标叠加、遮罩及按视口挑选待绘制的图块。 |
| [`backend/tests/`](../backend/tests/)、[`frontend/src/`](../frontend/src/) 与 [`frontend/e2e/`](../frontend/e2e/) | 后端 pytest、前端同目录的 Vitest 用例，打开输入与工作台布局回归及历史浏览器规格。验证范围见 [测试说明](testing.md)。 |
| [`scripts/`](../scripts/) 与 [`examples/`](../examples/) | 环境初始化、合成输入、回归及性能工具。配对清单和兼容接口样例见 [示例索引](../examples/README.md)。 |

## 兼容路径

首版的 `Catalog`、`JobManager`、`Snapshots` 和只读资源提供方仍由后端公开接口使用。旧图库、比较、JSON/CSV 导入及 ViewState 的部分前端组件仍有各自的模块测试。当前 `App.tsx` 挂载坐标工作台。接口说明涵盖现有坐标接口和兼容 API，早期设计取舍保留在首版计划与改造记录中。 [HTTP 接口](api-contract.md) · [OpenAPI](openapi.json) · [首版计划](../PLAN.md) · [坐标改造计划](patch-mode-redesign-plan.md)

运行与数据入口见 [使用指南](user-guide.md)，本轮问题见 [代码审查](code-review.md)。
