# PathoDynamics 坐标 H5 输入与导出

PatchVis 直接读取 `02_extract_coordinates.py` 生成的原始坐标 H5，无需转换为 JSON/CSV。一个 H5 对应一张 WSI 在一个参考 MPP 下的坐标；同一张 WSI 的多个 H5 分别形成集合。

## 选择与配对

选用上游任务状态为 `completed` 或 `empty`、已经停止写入的 `mpp_*.h5`。上游 `tables/coordinates_<time>.csv` 是任务索引，实际输入是其中 `coords_path` 指向的 H5。特征、组织 mask、预测结果 H5 不属于本协议。

确认当前来源后，点击「打开文件」，选择一张 WSI 和一个或多个 H5。单张打开会跳过同目录的清单，按所选关系检查几何与尺度。`image_uid` 必须非空，原样保留。PatchVis 不从 WSI 读取该 UID，也不要求与文件名相同。

批量打开时，点击「打开工作区」并选择含 `patchvis.json` 的目录。清单示例如下。

```json
{
  "wsi_dir": "slides/",
  "h5_dir": "coordinates/",
  "pairs": [
    { "wsi": "slides/A.svs", "h5": "coordinates/run-A/mpp_0p500.h5" }
  ]
}
```

`pairs` 优先，可引用深层文件。其余仅扫描两个指定目录的直属文件：先完整 stem 相等，再剥离明确的 `_mpp_<尺度>` 后缀匹配。不通过 UID、任意前缀、修改时间或排序猜测。原始 `mpp_0p500.h5` 不带 WSI 名称，使用 `pairs` 或单张选择即可。详见 [工作区格式](patch-workspace-format.md)。

上游 TCGA 路径中的 `image_uid` 来源于 `"TCGA:" + GDC file_id`，随后由 `slides.csv` 传入坐标文件。它不是患者 ID、文件名或文件内容哈希。H5 没有对应 WSI 的文件名/路径，应通过上游 `slides.csv` 核对原文件。

## 数据布局

| 字段 | 类型与语义 |
|---|---|
| `coords` | int64 `[N,2]`，level-0 左上角 x、y。 |
| `patch_id` | int64 `[N]`，原始稀疏 ID，不按过滤结果重编号；前端使用字符串传递。缺失时按源行派生并记录来源。 |
| `grid_indices` | int64 `[N,2]`，`coords // window_size_level0`。 |
| `tissue_fraction` | float32 `[N]`，有限值，范围 [0,1]。 |
| `parent_mpp_*` | 可选 int64 `[N]`，对应原粗尺度 H5 的行索引；-1 表示无有效父项。它不是父 patch ID。 |

核心属性包括非空 `image_uid`、`coordinate_system=level0_top_left`、`reference_mpp`、`reference_size`、`window_size_level0`、`tissue_threshold`。普通 stage02 文件还包含 `native_mpp_x/y`、`field_um_x/y`、`effective_reference_mpp`、`small_upsampling`，有父数据时包含 `parent_rule`。缺少可补足的物理标定时，只采用可靠 WSI MPP；无法可靠补齐时明确列出扩展原因，不能伪造普通兼容属性。

所有逐行数组须具有相同 N；ID 不重复。缺核心属性、错误 dtype/形状、无效组织比例、无法解释的数据布局等结构错误拒开。只接受文件内数据集，拒绝软链接、外部链接、虚拟数据集和外置存储。现有服务文件大小与 reader 行数限制继续生效，超限报错，不截断。

## 几何异常与空集合

边缘取整导致少数行越界时，不整文件拒绝。打开时选择：

- 默认跳过异常行：所有数组应用同一行掩码；保留原 ID 与源行序，摘要满足源行数 = 导入保留数 + 跳过数。
- 保留待处理：坐标保持原值，画布显示警示边框及有效交集，可删除和撤销。异常行禁止完整取图。

越界不超过 1 个 level-0 像素标为轻微，更大异常也报告原因。不会裁坐标、缩窗口或补白。合法源 `N=0` 与全部跳过形成的告警空集分别显示；取消或失败不会作为成功空集呈现。

## MPP、窗口与倍率

已保存的 `window_size_level0` 是取图依据。新切分按所选原生层的降采样比例计算 `reference_mpp`，然后按 H5 规范使用 Python `round` 换算 level-0 窗口。

```text
window_size_level0 = round(reference_size × reference_mpp / native_mpp_x)
field_um_x = window_size_level0 × native_mpp_x
field_um_y = window_size_level0 × native_mpp_y
实际输出 MPP_x = field_um_x / reference_size
实际输出 MPP_y = field_um_y / reference_size
```

例如 reference_size=224、native_mpp_x=0.247、reference_mpp=0.5 时，窗口为 453，不能改为向上取整的 454。JSON 不重复填写这些尺度。

新切分请求提交 `native_level` 和 `reference_size`。其中 `reference_size` 是所选层的 Patch 边长。只有 WSI 提供扫描物镜信息时，才显示物镜倍率除以该层降采样比例得到的倍率。新切分的 `small_upsampling` 为 `false`，导入既有 H5 继续遵循原校验规则。

“打开原图”返回完整 `reference_size × reference_size` 图像。新切分记录 `patchvis_native_level` 和 `patchvis_native_downsample`，标记与同一 WSI 的窗口匹配时直接从该原生层读取。既有 H5 仍按各自保存的窗口和参考尺寸取图。

## 草稿与默认兼容导出

增删写入当前服务的集合草稿，不修改原 H5/WSI。Undo 最多 20 步，仅当前编辑会话内保证。筛选、选中、图层与视口只保存在页面内存。

导出所有当前活动行，保留幸存源行顺序，新行追加，不重新编号 ID。普通输出保持上述 stage02 datasets、dtype 与物理属性，不默认添加自定义 format。原行组织比例保留。新行由 Slide 切分共用的 HSV Otsu 与形态学算法估算组织比例，并记录算法来源。不能用 tissue_fraction=-1 冒充普通兼容输出。残留异常行须删除或明确选择导出时跳过。

`parent_*` 默认继续引用原粗 H5 行号。只有明确选择编辑后的粗集合替换父目标，才按新行序和唯一完整包含关系重映射；不存在或无法唯一确定时写 -1。原 coarse 集合未打开不构成抹掉原索引的理由。

实际字段无法按普通规范表达时，界面列出原因，需明确选择扩展导出，并以 `patchvis_extensions` 说明原因。输出通过下载或所选服务工作区另存为新文件；目标已存在时拒绝覆盖。

## 下游兼容的边界

`03_extract_features.py` 读取 coords、patch_id、窗口和物理属性；`artifact_qc_common.read_coordinates()` 还会与调用记录核对 UID、MPP、数量。普通 H5 的字段兼容与接入完整 PathoDynamics 运行分开处理：调用清单中的 UID、MPP、patch_count、coords_path 及该运行要求的任务签名/哈希登记仍需一致。

不要用新 H5 覆盖既有运行产物来绕过完整性校验。新切分默认 UID 为 WSI stem；若下游要求 TCGA UID，可在创建时显式填写。PatchVis 的兼容测试使用合成 H5 和独立字段预期，不执行外部 PathoDynamics 流水线，也不承诺颜色/插值与 encoder transforms 逐像素相同。
