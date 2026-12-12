# PatchVis 参考项目、文献与核验记录

> 调研日期：2026-11-09。这里区分“参考项目已有能力”与“PatchVis 的设计推导”。资料核验基于官方仓库、文档与公开学术 API；本轮没有安装或运行参考软件，没有复现其性能。  
> 返回：[项目计划](../PLAN.md) · [详细架构](architecture.md)  
> 当前范围：**仅输入单张 slide 时只提供缩放、平移浏览，不生成 patch；不进行图像检索；patch 图像需要同时提供 slide 和有效坐标，才显示关联 slide 缩略图及局部位置。** 用户已有切块逻辑，待提供后再接入；参考项目的切块能力不构成当前实现要求。第 3–4 节保留早期检索调研记录，不构成当前实现需求。

## 1. 架构对照

| 参考项目 | 官方架构/能力 | 对 PatchVis 的启发 | 仍需 PatchVis 自行解决 |
|---|---|---|---|
| QuPath [S5] | JVM/JavaFX 桌面应用；core、processing、GUI、扩展模块分离 | 核心模型独立；格式和远程接入做适配器；扩展声明版本兼容 | patch 集合主模型、显式坐标绑定、跨数据源统一图库 |
| TissUUmaps 4 [S4] | 当前 4.0 beta 文档：React/TypeScript；core/storage/render/react/plugins；OpenSeadragon + WebGL 2 | 数据、存储、渲染与 UI 分离；独立渲染适配层和插件宿主 | patch 图片集合、坐标状态和上下文显示条件；原生 WSI 服务端解码 |
| napari [S6] | Python/Qt/Vispy；多维 layer 模型；npe2 声明式插件 | 用能力清单声明 reader/writer/command/widget；保持图像与位置标记分离 | slide–patch 领域模型、WSI 导航工作流、远程凭据与显式位置绑定 |
| large_image [S3] | Python slide 图像区域与缩略图读取；格式 source 包；可选 Girder 集成 | 读取器接口统一；格式能力插件化；数据读取与服务集成分开 | patch 业务、工作区和坐标校验/显示闭环 |
| OpenSlide [S1] | WSI 多分辨率读取、元数据、缩略图与 Python Deep Zoom 工具 | 复用经过广泛使用的大图解码和金字塔接口 | 图库、坐标导入、用户操作和领域模型 |
| OpenSeadragon [S2] | 浏览器深度缩放、tile sources、navigator、overlays | 将 slide 视图作为可替换渲染组件，复用成熟的 slide 缩放浏览接口 | 原生 slide 解码、坐标绑定；选中 patch 的定位标记及显示条件需单独设计 |
| CLAM [S7][S8] | coordinate-only patch 工作流、HDF5 坐标、按坐标读取 WSI、stitch/heatmap | 导入已有坐标时保留 patch_level、patch_size 和 attrs，按需读取区域像素 | 数据语义核对和坐标规范化；当前不接入其切块流程 |

推荐组合是借鉴这些项目的边界和接口，而非把任一项目的 slide/layer 工程直接作为 PatchVis 的核心实体。当前核心为 PatchRecord、不可变 PixelVersion 和独立修订的 LocationBinding；工作区服务统一保存元数据，缺少有效绑定时保持 patch-only 浏览。

## 2. 官方项目资料

### [S1] OpenSlide / OpenSlide Python

- Python API：<https://openslide.org/api/python/>
- 官网：<https://openslide.org/>

核实要点：

- `read_region(location, level, size)` 的起点在 level-0 坐标系。
- 原生层级尺寸和下采样由 `level_dimensions`、`level_downsamples` 提供。
- `get_thumbnail`、`properties` 和 `DeepZoomGenerator` 可分别用于 slide 缩略图、元数据与缩放浏览时的图像读取。
- MPP 等属性并非每个 slide 都存在，x/y 校准需要分别保留。
- OpenSlideError 具有 latching 语义：发生后该句柄后续操作仍会报错，除 `close()` 外。
- Python API 页面列出的许可为 GNU LGPL 2.1。

设计推导：用 SlideReader 隔离原生 API、句柄生命周期和坐标换算。不能将 Deep Zoom 层级当作 OpenSlide 原生层级，也不能从输出 patch 像素数直接推断 level-0 footprint。

### [S2] OpenSeadragon

- 官方站：<https://openseadragon.github.io/>
- TiledImage API：<https://openseadragon.github.io/docs/OpenSeadragon.TiledImage.html>
- Viewer API：<https://openseadragon.github.io/docs/OpenSeadragon.Viewer.html>

核实要点：

- 浏览器深度缩放与多种 slide 图像来源；支持 navigator、overlay 和插件。
- `imageToViewportCoordinates` / `imageToViewportRectangle` 提供图像像素到 viewport 的转换入口。
- `Viewer.addOverlay` 支持给指定 viewer 添加 overlay；不能据此推断其自动复制到 navigator。
- 官方站将许可标识为 New BSD。

设计推导：独立 Slide Viewer 复用深度缩放，打开单张 slide 不依赖 patch 坐标。Patch 关联的定位面板另行维护 overlay 和图像变换，仅在提供有效坐标时显示。原生 WSI 解码由读取器完成；缩放浏览按需读取 slide 图像，不创建 patch 或启动切块流程。

### [S3] large_image 与 Digital Slide Archive 生态

- 仓库：<https://github.com/girder/large_image>
- 文档入口：<https://girder.github.io/large_image/>
- API 入口：<https://girder.github.io/large_image/api_index.html>
- 图像读取 API：<https://girder.github.io/large_image/_build/large_image/large_image.tilesource.html>
- 许可：<https://github.com/girder/large_image/blob/master/LICENSE>
- Digital Slide Archive：<https://digitalslidearchive.github.io/digital_slide_archive/>

核实要点：

- 提供 `getRegion`、`getThumbnail`、`getTile`、`getMetadata` 等能力。
- 基础包与具体格式读取 source 包分离，格式包括 OpenSlide、DICOM、OME-TIFF、Zarr 等对应接入。
- 区域默认单位 `base_pixels` 表示最高分辨率像素；输出尺寸和读取尺度分别控制。
- 缩放显示层级与 OpenSlide 原生读取层级的编号方向不同，必须在适配器中归一化。
- Girder 集成、注释与任务工具是独立组件；large_image 是 Digital Slide Archive 使用的底层组件之一，不能据其 README 推断 DSA 的全部架构。
- 仓库许可为 Apache-2.0。

设计推导：首版可直接用 OpenSlide 建立最小读取器；以后需要其他格式时评估 large_image 适配器，不让业务层依赖多个库各自的层级语义。

### [S4] TissUUmaps 4

- 当前仓库：<https://github.com/TissUUmaps/TissUUmaps>
- 当前文档：<https://tissuumaps.github.io/docs/>
- 架构页：<https://tissuumaps.github.io/docs/development/code-architecture>
- 插件文档入口：<https://tissuumaps.github.io/docs/development/plugins>
- 当前许可文件：<https://github.com/TissUUmaps/TissUUmaps/blob/main/LICENSE>

**版本注意：核实的当前文档是 4.0 beta。不能把旧版 3.x 的 Flask 架构描述直接套到当前版本。**

核实要点：

- pnpm monorepo，React/TypeScript，Vite 构建。
- `@tissuumaps/core` 定义模型、存储接口、共享类型和插件契约。
- `@tissuumaps/storage` 提供数据 provider/accessor。
- `@tissuumaps/render` 是独立于 React 的命令式渲染；OpenSeadragon 用于图像/labels，WebGL 2 用于 points/shapes，SVG 用于交互绘制。
- `@tissuumaps/react` 负责 React viewer 和 adapter 集成；应用层管理工作区、缓存和插件宿主。
- 架构页未规定 Flask/Python 应用服务为当前版本的运行依赖。
- 当前 main 分支许可文件为 MIT，copyright 为 2025 TissUUmaps Core Team；该许可结论不外推到历史独立仓库。

设计推导：借鉴模型、存储、渲染、UI 和插件的边界；PatchVis 仍按原生 WSI 与本地/远程数据需求设计 Python 服务。TissUUmaps 的静态部署能力不能证明任意 WSI 或鉴权源可直接由浏览器读取。

### [S5] QuPath

- 仓库：<https://github.com/qupath/qupath>
- 扩展文档：<https://qupath.readthedocs.io/en/stable/docs/intro/extensions.html>
- 官方扩展模板：<https://github.com/qupath/qupath-extension-template>
- 许可：<https://github.com/qupath/qupath/blob/main/LICENSE>

核实要点：

- Java/JVM 桌面应用；仓库含 `qupath-core`、`qupath-core-processing`、`qupath-gui-fx` 等模块。
- 官方扩展模板使用 `qupath.lib.gui.extensions.QuPathExtension`，独立 Gradle 工程构建 JAR，声明兼容 QuPath 版本。
- 官方扩展机制具有安装/升级/管理、catalog 和手动 JAR 安装方式；也有 OMERO 等远程接入扩展。
- 仓库标识 GPL-3.0。

设计推导：核心数据和 GUI 分离，远程接入做扩展；参考模块边界，不预设要直接复用 Java 桌面代码。本轮没有核查具体 ImageServer 方法签名，不在 PatchVis 计划中依赖这些签名。

### [S6] napari

- 仓库：<https://github.com/napari/napari>
- 插件入口：<https://napari.org/stable/plugins/index.html>
- npe2 contribution 参考：<https://napari.org/stable/plugins/technical_references/contributions.html>
- 许可：<https://github.com/napari/napari/blob/main/LICENSE>

核实要点：

- Python、Qt、Vispy，采用多种图层表达图像、labels、points、shapes 等对象。
- 当前插件文档以 npe2 声明式 manifest 为主，提供 commands、readers、writers、widgets 等 contribution。
- reader 根据文件/目录能力匹配；writer 按 layer 类型和扩展名匹配；命令以 Python 名称注册。
- 仓库许可为 BSD-3-Clause。

设计推导：借鉴能力声明、命令/读写/面板分离；不是直接继承其通用 layer 模型。现有资料不能证明任意原生 WSI 和远程存储都开箱可用。

### [S7] CLAM 工作流

- 仓库及 README：<https://github.com/mahmoodlab/CLAM>

核实要点：

- coordinate-only 工作流存储每张 slide 的 HDF5 坐标，后续从 WSI 按需读取 patch。
- 特征 HDF5 记录特征及相关坐标，另有训练用 `.pt` 文件。
- stitch、分割预览和 heatmap 属于工作流中的不同输出。
- README 中存在 GPLv3 和非商业学术使用相关表述；具体复用应以最终选定版本的 LICENSE、依赖及模型条款一并核实，不能只根据一行 README 归纳所有授权。

CLAM 仅作为后续独立导入器的数据互操作参考，不属于 v0.1 必交范围，也不依赖其模型、训练或切块代码。

### [S8] CLAM 坐标实现核查

- 代码：<https://github.com/mahmoodlab/CLAM/blob/master/wsi_core/WholeSlideImage.py>
- 核查使用的原始文件：<https://raw.githubusercontent.com/mahmoodlab/CLAM/master/wsi_core/WholeSlideImage.py>

核实要点：

- coordinate-only 的 `process_contour` / `process_contours` 路径保存 level-0 候选坐标。
- `coords` attrs 包含 `patch_size`、`patch_level`、`downsample`、`level_dim`、`downsampled_level_dim`、`name`、`save_path`。
- 旧 image-bag 的 `_getPatchGenerator` 存在按 downsample/custom_downsample 缩放坐标的不同路径。
- 精确复现最终编码器输入还需要后续 resize、插值、crop/颜色处理，不能只保存 `patch_level + patch_size`。

以上是调研日默认分支代码行为。实施导入器时应固定到选定 commit、准备相应 HDF5 fixture，并为其他版本另建兼容规则。

## 3. 早期图像检索研究（历史资料）

以下论文保留为早期调研资料。当前 PatchVis 不实现图像检索、自动来源定位或匹配候选，因此这些论文不产生当前架构的算法、索引、接口或性能验收要求。

### [P1] Similar image search for histopathology: SMILY

- 作者：Narayan Hegde; Jason D. Hipp; Yun Liu; Michael Emmert-Buck; Emily Reif; Daniel Smilkov; Michael Terry; Carrie J. Cai; Mahul B. Amin; Craig H. Mermel; Phil Q. Nelson; Lily H. Peng; Greg S. Corrado; Martin C. Stumpe。
- 年份：2019。
- DOI：**10.1038/s41746-019-0131-z**。
- 原文：<https://www.nature.com/articles/s41746-019-0131-z>
- 元数据来源：<https://api.crossref.org/works?query.title=Similar%20image%20search%20for%20histopathology%20SMILY&rows=3&sort=relevance>

摘要概述：提出利用深度学习在病理图像库中寻找视觉相似图像的系统，以专家标注及病理专家评估检验检索结果。结果涉及组织形态、解剖来源和前列腺肿瘤 Gleason 分级等相似性，可用于从大规模档案中发现相关图像。

历史调研意义：说明 patch 可以作为视觉相似性查询，但语义相似不等于精确来源。当前方案直接要求提供 slide 与坐标，不采用该检索流程。

### [P2] Zero-Shot Whole Slide Image Retrieval in Histopathology Using Embeddings of Foundation Models

- 作者：Saghir Alfasly; Ghazal Alabtah; Sobhan Hemati; Krishna Rani Kalari; H. R. Tizhoosh。
- 年份：2024；首提 2024-09-06，v2 修订于 2024-09-12。
- arXiv：**2409.04631v2**。
- 原文：<https://arxiv.org/abs/2409.04631>
- arXiv DOI：<https://doi.org/10.48550/arXiv.2409.04631>，这是 arXiv 记录 DOI，不能据此推断期刊发表情况。

摘要概述：比较不额外训练的病理基础模型表示在 WSI 检索中的效果，评估涵盖 TCGA 的 23 个器官和 117 类癌症亚型。结果说明编码器选择会影响诊断相关检索的效果，检索系统和表示应分开评估。

历史调研意义：论文评价的是语义相关 slide 检索，不能用其指标证明 patch 原始位置。当前方案不引入编码器、检索器或向量索引，也不以该论文结果设定验收目标。

## 4. 早期学术检索过程与证据边界

按用户规定先访问公开学术 API，再整理学术结论：

1. Semantic Scholar：以 whole slide image patch retrieval localization 查询，接口返回 HTTP 429，本轮未取得可用论文元数据。
2. 用户给出的 arXiv `/search/` 地址返回 HTTP 404；改用 arXiv 官方 `/api/query`，取得 histopathology + retrieval 的实际记录。
3. PubMed：进行了 histopathology AND image retrieval 查询，但自动词汇映射过宽；未把仅有 PMID 的搜索列表当作已核实论文，也未用于上述引用结论。
4. CrossRef：查询 SMILY，取得完整题名、作者、年份及 DOI；另用 arXiv 摘要页核对 [P2] 版本和作者。

使用过的学术端点：

- <https://api.semanticscholar.org/graph/v1/paper/search?query=whole%20slide%20image%20patch%20retrieval%20localization&fields=title,abstract,year,authors,citationCount,externalIds&limit=10>
- <https://export.arxiv.org/api/query?search_query=all%3Ahistopathology%20AND%20all%3Aretrieval&start=0&max_results=10&sortBy=relevance>
- <https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=histopathology%20AND%20image%20retrieval&retmode=json&retmax=10>

上述为早期调研记录。当前需求分为独立单张 slide 浏览和 patch 浏览：前者只提供缩放、平移，无需坐标，不生成 patch；后者仅在提供 slide 和有效坐标时显示关联 slide 缩略图及局部位置。M0 验证读取、坐标转换和两种模式的显示条件，不验证检索或切块算法；用户现有切块逻辑待提供后再接入。

## 5. 本次最小工程契约的接口依据

这些资料用于核实库行为；并发数量、单 worker、sRGB 默认策略和导入事务是 PatchVis 的首版设计选择，不是参考库的强制架构。

### [S9] OpenSeadragon 的标准 Deep Zoom 地址推导

- 官方实现：<https://raw.githubusercontent.com/openseadragon/openseadragon/master/src/dzitilesource.js>

核实：未指定自定义图像根地址时，`zoom.dzi` 推导为 `zoom_files/`，实际请求为 `{level}/{column}_{row}.{format}`；格式来自描述文件。当前架构改用直接对应的标准地址，不依赖自定义路径覆盖。实际函数/字段保留第三方原始名称。

### [S10] FastAPI 的同步与异步执行

- 官方文档：<https://fastapi.tiangolo.com/async/>

核实：普通 `def` 路由/依赖由框架在线程池执行；`async def` 内直接调用的普通辅助函数不会自动转到线程池。PatchVis 将读取、颜色转换和编码整体交给有界执行器；这一选择不意味着 CPU 和磁盘性能已被验证。

### [S11] SQLite WAL

- 官方文档：<https://sqlite.org/wal.html>

核实：WAL 一般允许读写并行，但同一时刻只有一个写入者；依赖同机共享内存，不支持多机网络文件系统作为 WAL 数据库；仍需处理 SQLITE_BUSY。当前采用本机数据库、短事务和单批处理 worker，不引入跨机任务租约或多个 worker 竞争写入。

颜色与缩放参数另见 [S1]：OpenSlide Python 在有 profile 时提供 `image.info['icc_profile']` 和 `slide.color_profile`；转换到 sRGB 的 ImageCms 示例及 DeepZoomGenerator 的 `tile_size=254`、`overlap=1`、`limit_bounds=False` 已按官方 API 核实。输出时显式写入正确的 sRGB profile 是当前处理策略；无 profile 时按 sRGB 解释并记录假设。
