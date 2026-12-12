# Patch mode 坐标工作流实施验收

日期：2026-11-20。依据：[最新版 P0–P6 计划](patch-mode-redesign-plan.md)、[L01–L08 修改稿](patch-mode-operation-logic-modification.md)及用户五项明确取舍。

P0–P6 实施与核心闭环验收完成。旧入口清理、自动化回归、实际浏览器验证和文档更新均已完成；验收服务已停止，本轮专用临时文件及启动配置已清理并复查，详见第 7 节。

## 1．实施结果

| 阶段 | 已交付内容 | 主要实现位置 |
|---|---|---|
| P0 | 固定坐标集合、行、编辑、进度和导出协议；极简清单与明确配对规则 | `frontend/src/api/coordinates.ts`；本计划和输入规范 |
| P1 | 严格 H5 结构检查、行级异常跳过/保留、稳定稀疏 ID、完整参考尺寸取图 | `backend/patchvis/application/coordinate_h5.py`、`coordinate_store.py`、`coordinates.py` |
| P2 | 服务侧单张文件浏览、多个 H5、pairs 优先和非递归 stem 配对；逐文件错误独立呈现 | `frontend/src/components/CoordinateInputs.tsx`、`CoordinateWorkbench.tsx`；`backend/patchvis/application/coordinate_files.py` |
| P3 | WSI 空间画布、统一筛选/选中、图层并集遮罩、源序导航、框选和小地图 | `frontend/src/components/CoordinateCanvas.tsx`、`state/coordinate-selection.ts`、`rendering/coordinate-overlay.ts` |
| P4 | 左上角新增、单删/批删、20 步会话 Undo、草稿持久化、标准 H5 另存/单次下载及重开 | `backend/patchvis/application/coordinates.py`、`coordinate_export.py`；`frontend/src/components/CoordinateWorkbench.tsx` |
| P5 | 整片/矩形 ROI 切分、MPP/可靠倍率、组织阈值、步长/重叠率、1% 上采样容差 | `backend/patchvis/application/coordinates.py`、`coordinate_tissue.py`；`frontend/src/components/CoordinateInputs.tsx` |
| P6 | 新 App 入口、移除旧 ViewState 提交和旧自动导入编排、回归及说明文档；验收服务及本轮临时文件已清理 | `frontend/src/App.tsx`、`components/ServiceShell.tsx`；`backend/patchvis/application/directories.py`；本报告 |

当前草稿使用集合/坐标两张表；Undo 与操作进度为有界内存状态。未增加 UID 关联登记表、事件历史平台、服务端选择令牌、多人版本冲突协议或 ViewState 自动保存。

五项取舍的落实情况：

- 筛选结果直接替换同一个选中 ID 集合，首项为焦点；零命中清空选择。未命中坐标仍属于 H5 覆盖范围，服从未选中图层模式。
- 单张信任用户选定的 WSI/H5；批量 pairs 优先，其余仅按完整 stem 或明确的 `_mpp_<尺度>` 后缀配对。`image_uid` 只作必填元数据保留，不参与匹配。
- 普通导出保留 stage02 数据集、dtype、属性和原 ID；不默认加自定义格式名。仅实际存在扩展原因时要求明确选择扩展输出。
- 几何异常按行处理，结构错误按文件拒开；允许原生 0.252 MPP 切至 0.25 MPP，明显超分辨率目标被阻止。
- 旧主界面的图库比较、独立图片/JSON/CSV 导入、复杂任务中心和快照入口已卸载。保留底层旧 API 的回归测试，不执行旧库迁移或清空。

## 2．环境与输入

实际运行环境为本机 Windows 11、项目 `.venv`、FastAPI/OpenSlide/h5py 后端和生产构建后的 React/OpenSeadragon 页面。浏览器通过预览工具访问本轮专用的 8016 端口。

全部输入由保留的 [合成夹具生成器](../scripts/coordinate_fixture.py)生成：2048 × 1536 的三层 Aperio WSI，原生 MPP 0.252、物镜 40×；H5 覆盖多个尺度、深层 pairs、稀疏 int64 ID、父行索引及越界行。UID 刻意设置为与文件名无关的 `TCGA:synthetic-file-uuid-unrelated-to-filename`。

本轮没有复制或使用真实病理数据，也没有执行 PathoDynamics 流水线、训练、特征提取或远程部署。

## 3．自动化验证

| 检查 | 最终结果 | 范围与说明 |
|---|---|---|
| 后端完整测试集 | **412 passed, 2 skipped, 1 warning**，174.04 秒 | `backend/tests`；包含 48 项新坐标集合测试及原有底层回归 |
| 前端完整测试集 | **19 files / 120 tests passed** | 统一选择、编辑交互、输入表单、画布/遮罩及保留模块回归 |
| 生产构建 | **通过** | `tsc -b && vite build`；浏览器已加载最终构建的入口资源 |
| Ruff | **通过** | 本轮新增后端模块、集成文件、调整的测试及合成夹具脚本；禁用 Ruff 缓存 |

两个 skip 均来自 Windows 缺少创建符号链接权限（WinError 1314）：目录边界与旧清单解析的符号链接用例。Windows junction 越界测试通过。唯一 warning 为已安装 FastAPI/Starlette TestClient 关于 httpx 弃用的提示。

本轮完整回归曾暴露旧测试对“创建目录即自动导入旧清单、生成逐行任务和 ViewState”的依赖。已调整 `test_directory_workspaces.py`、`test_patch_workspaces.py` 和 `test_pathodynamics_h5.py`，使目录入口验证新行为，旧 parser/reader/canonical/snapshot 等校验改在明确的底层调用边界验证；没有新增 skip/xfail，也未为通过旧测试恢复已经裁剪的产品流程。

新增回归还覆盖了三个实际修正：同源 H5 的跳过/保留策略建立独立草稿；Delete/Undo 快捷键只作用于获得焦点的画布；合法源空 H5 与新建零结果切分显示不同提示。

复验命令从项目根目录执行。后端命令会重新生成指定的测试临时目录，复验后仍需清理。

```powershell
.venv/Scripts/python.exe -B -m pytest -q backend/tests --basetemp=.patchvis-qa/coordinate-redesign-20261120-final-pytest -p no:cacheprovider
```

```powershell
npm --prefix frontend test -- --no-cache
```

```powershell
npm --prefix frontend run build
```

## 4．实际浏览器验证

以下使用真实运行的应用页面完成操作；未将单元测试结果冒充浏览器操作。

| 场景 | 实测结果 |
|---|---|
| 新建工作区与批量打开 | 通过目录浏览选择根目录；深层 pairs 打开 0.25 MPP 的 1 行集合，stem 规则分别打开 0.5 MPP 的 6 行和 1.0 MPP 的 2 行集合；未配对 `edge.h5` 独立报错，不阻断成功项 |
| 单张打开与元数据 | WSI/H5 单独选择成功；无关 UID 原样展示；0.5 MPP、level-0 窗口 444 的完整焦点图像为 224 × 224，实际 MPP 0.4995、物理范围 111.888 μm |
| 筛选与图层 | 零命中后选中数为 0、无焦点，全部原坐标仍保留。像素读取确认原选中区域改走未选中遮罩，背景区域未改变；隐藏模式遮罩 alpha 为 255。相同 WSI 的 viewer 保持复用 |
| 新增、键盘、批删与 Undo | 在 level-0 左上角 `(1050,650)` 新增；分配 ID `9007199254740998` 并得到完整 224 × 224 图像。Home、Shift+方向键选择源序 ID `2,10`，确认批删后焦点为 `91`，Undo 恢复，最终 7 行 |
| 标准另存、拒绝覆盖与重开 | 导出 `qa-edited.h5`；再次同名另存，弹窗内显示输出已存在；新文件通过单张入口重开为 7 行 |
| 浏览器下载 | 导出后显示明确的下载链接，点击后链接移除；服务日志确认下载请求返回 HTTP 200。未对浏览器内部保存位置作假定 |
| 同源异常策略 | `edge.h5` 默认跳过：源 3、保留 1、跳过 2、异常 2；改用保留策略产生独立的 `edge (keep anomalies)` 草稿，保留 3 行，原跳过草稿仍在 |
| 保留异常行的处理 | ID `80` 显示原始 `(1605,50)` 坐标和 1 像素轻微越界提示，不请求完整图像；批删两条异常后剩 1 行，焦点回到有效 ID `7` |
| 整片切分与容差 | 目标 0.24 MPP 显示超出 1% 容差并禁用提交；0.25 MPP 放行。整片检查 54 个窗口，阈值 0.1 下保留 40 行，窗口 222，实际 MPP 0.24975，`small_upsampling=true`，默认 UID 为 `A` |
| ROI 切分与导出 | 画布框选 `(300,200,800,700)`，指定 stride 100、阈值 0；请求不同时发送 overlap，生成 12 行。导出 `qa-roi.h5` 成功 |
| 零结果切分 | 目标 0.5 MPP、输出边长 4096，窗口 8127，大于 WSI；完成为 0/0、无焦点，明确显示“切分结果为空（未生成 Patch）” |
| 响应式布局 | 1440 × 1000 桌面及 375 × 812 移动端实际截图已检查；移动端文档宽度与视口同为 375，无横向溢出，区域按列排列，字体为 Arial。测试后已清除视口模拟 |

最终页面的浏览器控制台无错误，服务错误日志无错误。截图和工具输出保留在本次会话中；本轮没有进行帧率或加载性能基准测试。

图层的完全显示、透明度极值、重叠选中优先和 DPR/边框行为另由画布/overlay 自动化测试验证；未把后台页面尚未重绘时的像素采样作为完全显示模式的浏览器实测证明。

## 5．导出文件的独立核对

对实际 UI 导出的两个文件，使用 h5py 按独立的期望值核对，并非只以“同一写入器写出、同一读取器重开”验收。

`qa-edited.h5`：

- 原始 6 行顺序及 ID 原样保留，包括大于 JavaScript 安全整数范围的 `9007199254740997`；新增 ID 为 `9007199254740998`，坐标为 `[1050,650]`。
- `coords`、`grid_indices`、`patch_id`、父索引为 int64，`tissue_fraction` 为 float32；网格等于坐标整除窗口 444。
- 原始组织比例与夹具的 6 个期望值一致，新增行组织比例为 1.0；父行索引为 `[0,0,1,0,0,1,-1]`。
- UID 原样保留，没有默认自定义 `format` 或 `patchvis_extensions`。源 H5 仍为原来的 6 行。

`qa-roi.h5`：

- 12 行按行优先排列，坐标为 `x = 300 + 100*i`、`y = 200 + 100*j`，其中 `i=0..3`、`j=0..2`；ID 为 `0..11`。
- 窗口 444、目标 MPP 0.5、stride 100、UID `A`；网格符合整除定义，float32 组织比例有限且在 `[0,1]`。
- 没有默认自定义格式或扩展标记。

后端测试另外使用既有严格 H5 reader 验证普通导出的字段可读性，并覆盖显式父目标重映射、标定缺失时的扩展选择、异常跳过、ID 溢出、取消及独占输出发布。

## 6．验证边界

- **下游文件兼容与完整流水线分开。** 已静态核对 PathoDynamics 的读取契约，并验证普通 H5 字段/类型/属性及现有 reader 可读；没有执行其完整流水线。接入既有运行仍需登记新的 coords_path、UID/MPP/count、任务和哈希，不能直接覆盖旧产物。
- **远程路径由服务拥有。** 本机自动化 HTTP 测试覆盖认证代理中的新入口、图像、导出和一次性下载；本轮未在 SSH 服务器部署新版，也未完成第二台真实服务的浏览器验收。历史 server211 证据不计入本轮结果。
- **组织比例算法可追溯。** 新增和切分共用缩略图 RGB 阈值估计并写入来源；原 H5 的组织比例保留。该算法不宣称复现上游模型分割。
- **会话与规模边界。** 草稿持久化；Undo 只保证当前打开会话，最多 20 步。页面状态不向服务端自动保存。未做多人编辑或百万坐标专项验收。
- **取消与错误覆盖。** 运行中取消、worker drain、失败重试和扩展/父目标边界有后端/前端自动化覆盖；未额外执行一次长时间真实浏览器取消演练。
- **审核表述。** [原独立计划审核](patch-mode-redesign-plan-review.md)保留历史适用范围，不代表本次精简版计划或全部实现已经重新独立复审。

## 7．临时文件清理结果

用户明确授权“关闭并清理”后，预览管理器确认 `patchvis-coordinate-redesign` 已由应用停止。清理前后均检查 IPv4 `127.0.0.1:8016` 和 IPv6 `[::1]:8016`，端口均未监听。

以下本轮专用目录已删除，并复查不存在：

| 路径 | 原用途 | 最终状态 |
|---|---|---|
| `.patchvis-qa/coordinate-redesign-20261120-inputs/` | 合成 WSI/H5、清单及 UI 验证导出的 `qa-edited.h5`、`qa-roi.h5` | 已删除 |
| `.patchvis-qa/coordinate-redesign-20261120-service/` | 本轮数据库、缓存、锁和下载工作目录 | 已删除 |
| `.patchvis-qa/coordinate-redesign-20261120-pytest/` | 首轮完整后端回归临时数据 | 已删除 |
| `.patchvis-qa/coordinate-redesign-20261120-final-pytest/` | 最终完整后端回归临时数据 | 已删除 |

此前分阶段产生的本轮临时目录也已复查不存在：`.coordinate-pytest-tmp/`、`.coordinate-regression-tmp/`、`.coordinate-policy-20261120-01-tmp/`、`.patchvis-qa/legacy-intake-contract-20261120-a75f23/` 和 `.patchvis-qa/legacy-intake-contract-20261120-a75f23-verified/`。

本轮运行生成的 7 个 Python bytecode 文件已删除并复查不存在：

- `backend/patchvis/application/__pycache__/coordinates.cpython-311.pyc`
- `backend/patchvis/application/__pycache__/coordinate_export.cpython-311.pyc`
- `backend/patchvis/application/__pycache__/coordinate_files.cpython-311.pyc`
- `backend/patchvis/application/__pycache__/coordinate_h5.cpython-311.pyc`
- `backend/patchvis/application/__pycache__/coordinate_store.cpython-311.pyc`
- `backend/patchvis/application/__pycache__/coordinate_tissue.cpython-311.pyc`
- `backend/patchvis/api/__pycache__/coordinate_routes.cpython-311.pyc`

已从 `.claude/launch.json` 中仅移除 `patchvis-coordinate-redesign` 一条配置，JSON 解析通过，原有 8 条配置保留。现有 Vitest 结果缓存仅移除本轮新增的 5 个坐标测试条目，原有 14 个测试条目及缓存文件保留。

最终复查无已登记的本轮项目内临时文件残留，未产生需要人工删除的 `.temp-delete/` 转存项。源码、测试、说明文档、生产构建和 `scripts/coordinate_fixture.py` 为交付内容，保留。未删除项目原有 QA 目录、缓存、用户数据库或外部 PathoDynamics 文件。

## 8．交付文档

- [当前操作说明](patch-mode-operation-logic.md)
- [工作区格式](patch-workspace-format.md)
- [PathoDynamics H5 输入与下游边界](pathodynamics-coordinate-input.md)
- [实现计划](patch-mode-redesign-plan.md)
- [审核与取舍记录](patch-mode-redesign-plan-review.md)
- [项目 README](../README.md)
- [合成夹具生成器](../scripts/coordinate_fixture.py)
