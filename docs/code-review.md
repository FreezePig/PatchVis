# PatchVis 静态代码审查

**结论 `REVISE`**

审查日期为 2026-12-12。基于当前工作区源码、[坐标工作流](patch-mode-operation-logic.md)、[H5 契约](pathodynamics-coordinate-input.md)和[改造计划](patch-mode-redesign-plan.md)，核对目录与服务入口、坐标读取、选择、草稿、切分、导出和测试入口。问题来自静态代码路径与契约对照。

## 必改项

1. **[P1] 重映射父行时可以写出倍率标签与目标集合不一致的 H5。** 导出表单以切片身份筛选，后端检查字段名、集合 ID、切片版本和越界行，但未核对 `parent_mpp_*` 的倍率。多尺度工作区可以将 `parent_mpp_1p000` 指向同一 WSI 的 2.0 MPP 集合，导出仍成功，写入的行号却对应另一套粗尺度数据。最小修复是在后端提交导出前验证字段声明的 MPP 与目标 `reference_mpp` 使用同一规范化尺度，并让表单按同一规则提供目标。 [父集合选项](../frontend/src/components/CoordinateInputs.tsx#L145) · [父集合校验](../backend/patchvis/application/coordinates.py#L562) · [写回索引](../backend/patchvis/application/coordinates.py#L590)
2. **[P1] 默认 Playwright 命令仍执行旧主界面的用例。** 例如 `workbench.spec.ts` 等待 `gallery`，若干 Slide 用例读取 `/view-state` 作为视口保存的依据。当前入口挂载 `CoordinateWorkbench`，提供 `coordinate-viewer`，视口保存在页面内存。这些断言会因界面与契约已经替换而失败，不能用默认命令验收当前坐标工作流。最小修复是让默认入口运行一条以目录工作区和 WSI/H5 为输入、覆盖打开／编辑／导出的浏览器用例，并保留旧用例供历史回溯。 [Playwright 配置](../frontend/playwright.config.ts#L4) · [旧图库断言](../frontend/e2e/workbench.spec.ts#L7) · [旧视口断言](../frontend/e2e/slide-loading.spec.ts#L42) · [当前入口](../frontend/src/App.tsx#L4)

本次审查采用只读静态检查。项目整理更新文档与 Git 忽略规则，未修改上述业务和验证代码。自动化及浏览器历史结果见 [改造验收](patch-mode-redesign-acceptance.md)。
