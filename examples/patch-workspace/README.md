# Slide 与坐标工作区模板

将 [patchvis.json](patchvis.json) 复制到服务允许的工作区根目录，建立 `slides/` 和 `coordinates/`，分别放入 WSI 和 stage02 坐标 H5。

例如 `slides/A.svs` 可配对 `coordinates/A.h5` 或 `coordinates/A_mpp_0p500.h5`。若 H5 名称只有尺度，或文件在子目录，参照 [显式配对清单](../pathodynamics-h5/patchvis.json)填写 `pairs`。窗口、参考尺寸和 MPP 来自 H5 属性。

在网页选择所属服务，新建工作区并选择该根目录。已有工作区可点击“重读批量清单”。 [工作区格式](../../docs/patch-workspace-format.md) · [H5 契约](../../docs/pathodynamics-coordinate-input.md)
