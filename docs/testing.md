# 测试环境与复现

当前坐标工作流由后端集成测试、前端组件测试和浏览器回归覆盖。浏览器验收的已有记录与默认 Playwright 入口见下文。

| 层 | 工具/入口 | 检查对象 |
|---|---|---|
| 领域与图像 | pytest，test_geometry / test_imaging / test_executor | 契约夹具、严格采样、ICC/EXIF/透明背景、原生 SVS/TIFF、句柄和执行容量 |
| 工作区与故障 | FastAPI TestClient + 临时 SQLite | 目录发现、坐标集合增删、切分、导出、版本校验、代理、取消和故障恢复 |
| 前端状态 | Vitest + Testing Library | 坐标工作台、画布覆盖与选择、H5 表单、服务查询隔离及兼容组件 |
| 浏览器与 TCP | 浏览器验收记录、Playwright、`scripts/live_smoke.py` | 当前坐标工作流的既有浏览器验收和首版界面/TCP 兼容验证 |

## 环境隔离

Python 使用项目 `.venv`，Node 使用 `frontend/node_modules`；锁文件固定本轮安装版本。各后端测试使用临时目录与独立 SQLite 数据库，API/worker 关闭后释放 OS 锁。真实进程退出用例调用 os._exit，分别在事务提交前与提交后退出，再用新服务实例确认完整批次与 checkpoint 同步恢复。

远程契约测试启动两套独立 TestClient/数据库，通过 MockTransport 转发到真实 provider 路由；它允许可控断网、认证、提供方身份变化等故障注入，不能据此声称实际网络吞吐。独立 Uvicorn 8000/8001 的 live_smoke 补足 TCP 链路验证。

坐标闭环使用 [`coordinate_fixture.py`](../scripts/coordinate_fixture.py) 生成合成 WSI 与 H5，并用独立的服务数据目录和允许根。首版浏览器夹具 `frontend/e2e/helpers/workspace.ts` 则使用公开的工作区、上传、导入和视图 API 构造历史测试数据。

## 打开输入与坐标工作台布局回归

在项目根目录执行 `npm --prefix frontend run dev`，再从另一个终端运行以下两组规格。默认连接本机 5173 端口，其他地址可通过 `PATCHVIS_BASE_URL` 指定。默认使用 Playwright Chromium，使用本机 Edge 时可在 PowerShell 中先执行 `$env:PATCHVIS_BROWSER_CHANNEL = "msedge"`。

```sh
npm --prefix frontend run test:e2e -- e2e/open-inputs.spec.ts e2e/coordinate-layout.spec.ts
```

[输入用例](../frontend/e2e/open-inputs.spec.ts) 从空白页和已有工作区检查以下行为。

- 本机两个主按钮首次点击即请求对应的系统窗口。取消后可重试，系统窗口失败后可从列表打开。单张 WSI 进入切片模式，有清单的目录只批量打开一次。
- 切换服务器后通过代理跨子目录点选 WSI 和 H5。「打开工作区」只列文件夹，可直接确认子目录。窄屏检查长文件名、文件夹名和路径是否造成横向溢出。
- 受管服务可从空目录或读取失败的目录返回，未开放任何目录时可切换来源。旧服务先确认目录再点选文件。检查列表中没有路径输入框或跳转提示，取消和浏览都不会自动提交选择。

[布局用例](../frontend/e2e/coordinate-layout.spec.ts) 检查最小栏宽、大编号、分隔线、两种模式的缩放入口、长名称和临时消息前后的视口边界。

两组用例都在浏览器中加载实际应用和 OpenSeadragon，拦截服务请求并返回合成切片与坐标。系统选择框用接口响应模拟。无需启动后端或访问真实服务器。目录授权、取消后数据库状态与路径校验见 [本机选择测试](../backend/tests/test_native_picker.py) 和 [直接打开测试](../backend/tests/test_direct_open.py)。真实系统弹窗、WSI 解码与 H5 持久化需要另行验证。

## 原生层与长距离回访

2026-12-14，[#9](https://github.com/FreezePig/PatchVis/issues/9)。同下节的 70,984×46,885 SVS、Edge 无头生产构建、DPR 1、1088×931 画布。比较 `6dc47e6` 与原生层优化 `d8848de` 及浏览器缓存改动。每轮使用新页面与服务端清空后的图像缓存，保留系统文件缓存。取三轮整屏清晰时间中位数，单位毫秒。测试使用本机双服务代理，未测真实公网、SSH 或跨软件速度。

| 动作 | 本机 | 代理 |
|---|---:|---:|
| 40× 新区域 | 146 → 147 | 214 → 212 |
| 10× 定位 | 444 → 136 | 475 → 197 |
| 10× 平移 | 416 → 119 | 416 → 173 |
| 2.5× 定位 | 906 → 155 | 890 → 210 |
| 2.5× 平移 | 572 → 104 | 566 → 150 |

接续下节的 0.125 平移，图宽归一化的纵坐标保持 0.26。依次将横坐标设为 0.53、0.68、0.47、0.30，图像缩放比分别为 0.25、0.25、0.0625、0.0625。直接定位，观察目标层绘制与加载完成。另以 1∶1 从 0.21 起每次沿横轴平移 0.024 图宽，连续 24 个视野后回到起点。直连三轮中位数从 116 降到 14 毫秒，回访图块请求从 25 降到 0。每次视野停留短于预取延时，便于区分主动预取和已解码缓存的作用。

回归入口包括 `test_imaging.py` 的近整数、边缘、重叠与保守回退，`test_image_loader.py` 的旧缓存隔离，`test_cache_budget.py` 的内存和磁盘预算，以及前端 `tile-policy`、`tile-warmup`、`coordinate-tiles` 单元测试和 `coordinate-layout.spec.ts` 的真实查看器切档与底图检查。快速连续缩放另在 DPR 1 和 2 各检查三个停点，每处 17×17 网格均有目标层覆盖。图块精度检查不等同于全片逐像素一致。

## WSI 平移、缩放与回访

2026-12-14，[#7](https://github.com/FreezePig/PatchVis/issues/7)。基线 `7bb87b8` 与实现 `062086f`。上面的布局规格新增 16,384×16,384 合成切片，用实际 OpenSeadragon 从 40× 缩到 12.4×。基线请求了多余的 DZI 12 层，修复后中心四块来自 13 层，无 12 层请求。另一路径从 40× 缩到 20×，确认 DZI 14 层边缘能继续加载，13 层评分并列时不会挤掉清晰层。升级 OpenSeadragon 时要重跑这两条用例，确认 `update-level` 事件仍提供同一轮的候选数组，并在选择下一层之前读取 `maxTilesPerFrame`。

[QuPath 的 DefaultImageRegionStore](https://github.com/qupath/qupath/blob/1657097fdf3db1c9822ea8571f6f6d73817a0048/qupath-core/src/main/java/qupath/lib/images/stores/DefaultImageRegionStore.java) 按视野中心距离排列请求，用缓存、较低分辨率和缩略图补齐缺口。PatchVis 保留中心优先和已有图像的覆盖，在概览就绪后进一步把新请求留给目标层，放大时排除目标视野外的边缘。两者没有做跨软件速度对比。

### 实片复测

在隔离数据目录中只读引用同一张 70,984×46,885、四个原生层级的 Aperio SVS。生产构建，Edge 无头浏览器，1680×1050，DPR 1，画布 1088×931。直连和本机双 Uvicorn 服务代理各测三轮，每轮新建浏览器上下文并清空编码及原生缓存，保留操作系统文件缓存。通过 `tiled-image-drawn` 观察抵达指定中心与缩放比后的目标层，整屏以目标层覆盖中心且 `getFullyLoaded()` 为真记录。时间从发起操作算起，包含缩放动画，未加网络空闲等待。表中为三轮中位数，单位毫秒。

| 动作 | 直连整屏，前 → 后 | 代理整屏，前 → 后 | 最终 DZI 层 / 图块数 |
|---|---:|---:|---:|
| 1∶1 平移到新区域 | 211 → 143 | 310 → 242 | 17 / 25 |
| 缩到 0.31 | 1112 → 512 | 1311 → 562 | 16 / 56 |
| 放大回 1∶1 | 245 → 243 | 243 → 244 | 17 / 25 |
| 连续平移后返回首个位置 | 127 → 10 | 126 → 10 | 17 / 25 |
| 缩到 0.125 | 477 → 312 | 428 → 343 | 14 / 20 |
| 0.125 平移 | 425 → 378 | 461 → 394 | 14 / 24 |

从全片稳定后开始，纵坐标固定为图宽的 0.26，横坐标依次为 0.42、0.45、0.48、0.51、0.42、0.63 倍图宽。在 0.45 处缩小后放大，回到 0.42 后再次缩小。平移直接定位，缩放保留动画。0.31 时中心清晰时间直连 596 → 245 毫秒、代理 645 → 244 毫秒，两者请求中位数均从 74 减至 56。放大返回时请求从 9 减至 0，完成时间仍受动画时长影响。未测外网、SSH 或不同扫描仪的表现。

## 命令

运行 `python scripts/bootstrap.py` 安装依赖。完整命令与启动配置见 [使用指南](user-guide.md)。

- 后端/前端/构建：`.venv/Scripts/python -I scripts/check.py`
- 坐标流程既有浏览器验证见 [改造验收](patch-mode-redesign-acceptance.md)。`npm --prefix frontend run test:e2e` 及 `scripts/check.py --e2e` 当前仍收集 `frontend/e2e` 下的首版规格，依赖旧界面与 ViewState。可见 [静态审查的问题与修复范围](code-review.md#必改项)。
- TCP 资源链路：`.venv/Scripts/python -I scripts/live_smoke.py`
- 100k 性能：`.venv/Scripts/python -I scripts/benchmark.py --slide .downloads/aperio-cmu-small/CMU-1-Small-Region.svs`
- 首版大切片浏览器基准及对应页面要求见 [Slide 加载优化记录](slide-loading-performance.md)。
- 缓存规模/原生解码：`.venv/Scripts/python -I scripts/slide_io_benchmark.py --output reports/slide-io-rerun.json`；附加`--dzi-level 13`可检查放大阶段的原生读取。

2026-11-10新增test_slide_performance.py、test_handle_pool.py、SlideViewer.test.tsx和slide-loading.spec.ts，覆盖缓存复杂度、容量、304资源/认证校验、请求合并、ICC复用、有界句柄并行与失败重试。结果和成熟项目参考见[Slide加载优化记录](slide-loading-performance.md)。

首版 Playwright 复现使用对应版本的 API、Web 和 provider fixture。API 与 Web 默认端口 8000 与 5173，provider 使用 8001 并需要官方样本。基准输入、硬件和原始产物记录在本地 `reports/` 中。

## 测试输入与证据边界

官方小型 Aperio SVS 下载源： https://openslide.cs.cmu.edu/download/openslide-testdata/Aperio/CMU-1-Small-Region.svs 。SHA-256 `ed92d5a9f2e86df67640d6f92ce3e231419ce127131697fbbce42ad5e002c8a7`，1,938,955 bytes，2220×2967，只有一个原生层级。它验证真实 Aperio 解码与位置，但不代表大型多层 WSI 性能。非整数层级另用 generic tiled TIFF（真实 OpenSlide 解码）验证。

缺源 ICC 按 sRGB 解释并记录 assumed_srgb；有 ICC 的 LAB→sRGB 与透明通道合成使用可控输入。测试不能证明未知仪器或扫描仪的临床色彩校准。PNG/JPEG 小图回退与原生读取能力分别记录。

性能中的 cold 指清空 PatchVis 派生缓存，没有清空 OS 文件缓存或原生 decoder 缓存。不能标成冷磁盘测量。当前硬件高于 PLAN 初始基线；不会将本机结果外推至计划中的 8 CPU / 16 GB 主机或外网 RTT/带宽。

已知工具限制：本环境 Playwright 有界面 Chromium 启动报 spawn UNKNOWN，headless 流程可用；应用浏览器预览面板因隐藏页面节流，未能提供可靠前台时序，不能用 headless 结果代替此前台测量。FastAPI/Starlette TestClient 对 httpx 0.28 发出上游弃用警告；功能测试仍通过，未屏蔽该警告。

验收结果与对应测试矩阵见 [verification.md](verification.md)。
