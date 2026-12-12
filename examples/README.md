# 输入与历史契约示例

当前应用使用 WSI + H5，或在 Slide mode 生成坐标。下列模板只提供清单，路径需替换为所选服务工作区中的实际文件。

## 当前工作区清单

- [按文件名称配对](patch-workspace/patchvis.json)：仅需 `wsi_dir` 与 `h5_dir`，默认只扫描直属文件。H5 stem 完全相等优先，其次匹配 `<WSI stem>_mpp_<尺度>`。
- [原始 PathoDynamics H5 显式配对](pathodynamics-h5/patchvis.json)：使用 `pairs` 指定 WSI 与原始 `mpp_0p500.h5`；也可指定深层文件，不要求重命名或转换。

单张打开不需要清单，直接在服务文件浏览器选择一张 WSI 和一个或多个 H5。`image_uid` 只作为 H5 元数据，无需复制到 JSON。窗口、输出边长与 MPP 从 H5 读取。详见 [工作区格式](../docs/patch-workspace-format.md)与 [H5 规范](../docs/pathodynamics-coordinate-input.md)。

可用保留的合成夹具脚本在一个尚不存在的新目录生成可运行的 WSI/H5 输入：

```powershell
.venv/Scripts/python -I scripts/coordinate_fixture.py .patchvis-qa/my-coordinate-inputs
```

夹具包含多尺度、稀疏大 ID、轻微/较大边界异常与深层 pairs；未配对 `edge.h5` 用于检查文件级问题。它不读取项目或患者数据。测试后只清理本次明确生成、已不再使用的目录。

## 保留的旧契约样例

以下用于既有底层 API/采样回归，不是当前界面的导入格式：

| 文件 | 用途 |
|---|---|
| [旧坐标清单](manifests/import-coordinates.v1.json) | 旧像素版本/绑定 API 合成引用。 |
| [旧图片清单](manifests/import-images.v1.json) | 独立图片及可选位置绑定。 |
| [采样边界](contracts/sampling-case.v1.json) | 浮点区域规范化、层级与输出几何。 |
| [旧项目快照](manifests/project-export.v1.json) | 旧元数据历史格式，不能导入新坐标工作流。 |
| [旧倍率 JSON](patch-workspace/coordinates/A.20x.json) | 历史示例；不在新工作区清单中使用。 |

其中 ID/版本/尺寸均为合成占位，`example.invalid` 不是实际服务地址。旧 Gallery、比较、JSON/CSV/图片导入、绑定修订与快照界面已退出当前主流程；本次不迁移旧库，也不删除历史示例或用户记录。
