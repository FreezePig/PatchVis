# PatchVis v0.1 验收记录

首次验证：2026-11-09；真实大切片加载优化与回归：2026-11-10。实现范围依据 PLAN.md 和 docs/architecture.md；原始规划保留为设计依据，以下以实际执行证据为准。新增性能对比见 [Slide加载优化记录](slide-loading-performance.md)，下方初始性能基线保留原测量条件。

## 环境与输入

- Windows 11 Education（10.0.26200），Python 3.11.5，Node 22.20.0 / npm 10.9.3。
- OpenSlide 4.0.1、openslide-python 1.4.7、Pillow 12.3.0、FastAPI 0.162.2、Pydantic 2.14.3；完整锁文件位于项目根目录和 frontend。
- 官方 Aperio CMU-1-Small-Region.svs，2220×2967，一层原生金字塔，1,938,955 bytes，SHA-256 `ed92d5a9f2e86df67640d6f92ce3e231419ce127131697fbbce42ad5e002c8a7`。
- generic tiled pyramidal TIFF：测试生成、真实 OpenSlide 解码，包含 1 / 3.2 / 8 非整数下采样；PNG/JPEG、EXIF 方向、透明背景、有效/无效/缺失 ICC 分别验证。
- 性能主机为 24 逻辑 CPU、31.14 GiB RAM，本地工作盘；未独立核实 SSD 型号，硬件高于 PLAN 初始基线，不将数值外推到其他机器。

## 验收矩阵

| 能力 | 已执行验证与文件 | 结果 |
|---|---|---|
| 单 slide 浏览 | 独立DZI、254 tile/1 overlap、完整原点、平移缩放/适应窗口、左侧工具/切片名、40px倍率读数、1/10/20/40×与自定义倍率、未知标定/保存重开；打开/刷新后patch数不变；test_acceptance + workbench.spec + slide-controls.spec | 通过 |
| patch-only / 有效坐标 / 无效坐标 | 图像可导入，slide_hint 不建立绑定，错误位置保留报告，关联视图只在有效绑定时出现；test_acceptance + workbench.spec | 通过 |
| 像素与位置分离 | 修正/删除显示位置不改变历史 PNG；重新绑定得到新 binding_id，旧 context 身份拒绝；显式新配方产生 v2；test_acceptance + integration.spec | 通过 |
| 异步与缓存资格 | 模式/工作区/patch/像素/绑定/完整资源身份、迟到响应、缓存、图片 onload 代次、同工作区重开；前端 Vitest | 通过 |
| JSON/CSV 导入 | 重复 ID 预检、import_id 幂等/冲突、跳过/冲突、缺失图像、部分成功、浮点取整与原值保留；test_acceptance + integration.spec | 通过 |
| 确定性采样与颜色 | 既有 sampling fixture、非整数原生层级、精确范围、越界/旋转/竞争参数拒绝、ICC 转换与 sRGB 嵌入；test_geometry + test_imaging | 通过 |
| 上传与资源 | 受管上传、重开、源目录边界、越界路径、发现错误、版本变化拒绝缓存命中；test_service + integration.spec | 通过 |
| 导入事务与恢复 | 每批数据/行报告/checkpoint 原子提交、提交前后故障、真实 os._exit、重启 interrupted、唯一恢复；test_recovery + test_process_crash | 通过 |
| 任务取消/错误重试 | 只保留完整批次、持久 cancel_requested、拒绝重复 active resume、continue / retry_errors；test_recovery | 通过 |
| 容量隔离 | 4 个交互读取、16 等待、独立批处理；429 retryable、事件循环健康路由、排队/运行取消及安全关闭；test_executor + test_service | 通过 |
| 一个远程资源服务 | 两套数据库/真实 provider 路由，认证、只读接口、断线/重连、提供方身份更换拒绝；test_remote | 通过 |
| 实际两进程 HTTP | 两个 Uvicorn 服务 8000/8001，真实 Aperio 区域/缩略图/DZI/JPEG、快照缺源、重新连接后同像素；live_smoke | 通过 |
| 迁移与保存重开 | 空库恢复示例3 patch/3像素/3绑定，原始输入、当前指针和历史保留，源缺失/重绑与凭据隔离；test_acceptance + test_remote + integration.spec | 通过 |
| 图库/比较/键盘/小屏 | 稳定分页100、字段筛选、懒加载、键盘焦点、多选比较、持久视图、375/390 px无横向溢出；前端测试与浏览器检查 | 通过 |

## 自动化结果

- 后端完整检查：145 passed，0 failed，0 skipped；`reports/backend-tests.xml`、`reports/coverage.xml`。覆盖率约88%，API95%；覆盖率仅统计 pytest 执行，不把真实浏览器或独立 Uvicorn 执行算入该值。
- 前端状态与组件：58 passed（9 文件）。生产 TypeScript/Vite 构建通过，OpenSeadragon 按需加载。
- 基础浏览器验收：workbench.spec.ts 4 passed。
- 扩展浏览器验收：integration.spec.ts 3 passed，包含实际上传、JSON/CSV、快照导入、位置编辑/删除/重绑、新像素版本、真实远程 SVS 浏览。
- 完整浏览器测试最终同轮12 passed，0 failed，0 skipped，JUnit位于`reports/browser-tests.xml`；包含基础4项、扩展3项、Slide加载/重试2项、倍率与全幅布局2项和200次切换性能1项。
- 浏览器自动化性能：200 次切换 p50=62.6 ms，p95=79.2 ms，原始报告 `reports/browser-performance.json` 明确注明 headless/viewport/方法；不将此数值作为 PLAN 前台页面指标的完成证据。
- 实际TCP验收：初始`reports/live-remote.json`及优化后`reports/slide-loading-remote-final.json`均为result=passed。
- Ruff、生产依赖 npm audit：通过，npm audit 未发现已报告漏洞；不是独立安全审计。

## 性能基线

`reports/performance.json` 使用 FastAPI ASGI TestClient + 实际 SQLite/OpenSlide，包含序列化，不包含 TCP 或浏览器。

| 工作负载 | 次数 | p50 (ms) | p95 (ms) |
|---|---:|---:|---:|
| 100k 元数据，分页100 | 100 | 29.848 | 36.501 |
| 100k 元数据，已有字段筛选+分页100 | 100 | 121.003 | 146.116 |
| 两并发区域读取，清空派生缓存，后台关闭 | 40 | 61.114 | 76.198 |
| 两并发区域读取，派生缓存热，后台关闭 | 40 | 17.469 | 36.440 |
| 两并发区域读取，清空派生缓存，后台导入中 | 40 | 68.802 | 104.767 |
| 两并发区域读取，派生缓存热，后台导入中 | 40 | 28.902 | 58.853 |

背景导入测量结束时任务仍为 running，证明读图测量与导入实际重叠。cold 只表示 PatchVis 派生缓存被清空；OS/原生解码缓存未清空。读取输出256×256，真实小型 SVS，不代表大体积多层 WSI。

独立进程 loopback TCP（30次，PNG sRGB，单并发）：provider service RTT p50/p95 = 1.182/1.603 ms，工作区网关缓存读取 = 23.091/24.389 ms。观察到的有效载荷速率326,521 bytes/s是该串行测量过程的结果，不能当作物理网卡带宽或外网吞吐。

## 本轮修复的端到端问题

- 同工作区再次打开演示时，restore 只依赖 workspace_id，可能停在恢复状态；增加独立 restoreSequence 和迟到完成校验，恢复完成前暂时禁用模式按钮，避免恢复的旧模式覆盖刚点选的模式。
- 本机资源服务请求继承环境代理时可能被代理转发；资源连接器明确直接连接，并验证真实 TCP 链路。
- 来源最新版本不能按不透明 fingerprint 字符串排序；发现以登记顺序返回最新版本，历史版本继续可寻址。
- 导入完成前关闭任务面板可能使图库停在旧数据；工作区生命周期持续观察活跃任务，批次/状态变化刷新图库与集合，空闲时停止轮询。
- 旧图片 DOM onload 不能给新身份的图像报就绪；使用独立加载代次并检查当前身份。

## 未扩大承诺的范围

2026-11-10 已使用当前工作区上传的70984×46885、4层金字塔真实切片验证独立浏览与加载性能；没有对应的用户坐标清单，不能声称其坐标规则已验证。未测试其他扫描仪格式、Linux/macOS、外部网络、真实服务器/HTTPS 配置、临床色彩校准、极大快照内存峰值。标签只读，未实现的检索/切块/CLAM/协作同步按计划不属于 v0.1。

Playwright headful Chromium 在本机工具环境中启动报 spawn UNKNOWN，headless 浏览器功能验收正常。应用浏览器面板在尝试计时期间处于隐藏状态，requestAnimationFrame 被暂停且调用超时，未取得可信的前台页面性能结果；本轮只报告明确注明 headless 的自动化切换基线，不把它冒充前台桌面结果。FastAPI/Starlette TestClient 有一个关于 httpx 的上游弃用警告，未屏蔽，也未影响测试通过。

所有依赖、代码和报告保留在本地工作目录。该目录初始不含 Git 仓库，本轮未初始化、提交或推送。
