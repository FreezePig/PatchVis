# 原始 PathoDynamics H5 输入

本目录仅包含工作区入口模板，不包含真实 WSI 或坐标数据。

在现有 WSI 与坐标文件的共同父目录准备 `patchvis.json`，按实际相对路径修改 `slides[].path` 和 `coordinate_sets[].path`，将 `image_uid` 替换为上游 `slides.csv` 中的真实值。H5 属性中的 UID 必须一致。

坐标文件直接选 `02_extract_coordinates.py` 已完成的 `mpp_*.h5`，不先导出 JSON。0.25、0.5、1.0 是参考 MPP，单位 µm/px，不应直接当成固定 40×、20×、10×。

需要多个 MPP 时添加多个 coordinate_sets 项，每项使用不同集合 ID。没有扫描物镜倍率时也能按 H5 保存的物理尺度显示。

完整输入规则、字段、倍率关系和验证边界见 [输入说明](../../docs/pathodynamics-coordinate-input.md)。
