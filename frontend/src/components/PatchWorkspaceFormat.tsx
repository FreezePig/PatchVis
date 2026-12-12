import { Modal } from './shared';

export const h5WorkspaceTemplate = {
  format: 'patchvis-workspace', version: '1.0',
  slides: [{ id: 'slide-a', path: 'slides/A.svs', image_uid: 'TCGA-LUAD:example-slide' }],
  coordinate_sets: [{ id: 'a-mpp-0500', name: 'A / 0.5 µm/px', slide_id: 'slide-a', path: 'coordinates/mpp_0p500.h5', format: 'pathodynamics-h5' }],
};
export const workspaceTemplate = {
  format: 'patchvis-workspace', version: '1.0',
  slides: [{ id: 'slide-a', path: 'slides/A.svs', scan_magnification: 40 }],
  coordinate_sets: [{ id: 'a-20x', name: 'A / 20×', slide_id: 'slide-a', path: 'coordinates/A.20x.json' }],
  image_sets: [{ id: 'loose-patches', name: '独立 patch 图片', images: [{ id: 'image-001', path: 'patches/001.png' }] }],
};
export const coordinateTemplate = {
  format: 'patchvis-coordinates', version: '1.0', slide_id: 'slide-a',
  coordinate_space: 'slide_level0', magnification: 20, patch_size_px: [256, 256],
  patches: [{ id: 'patch-001', x: 1024, y: 2048 }, { id: 'patch-002', x: 1536, y: 2048 }],
};
function download(name: string, content: object) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(content, null, 2) + '\n'], { type: 'application/json' }));
  const link = document.createElement('a'); link.href = url; link.download = name; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function PatchWorkspaceFormat() {
  return <div className="workspace-format">
    <p>PathoDynamics 的 <code>02_extract_coordinates.py</code> 输出可直接作为输入。保留原始 Slide 和 <code>mpp_*.h5</code>，用 <code>patchvis.json</code> 明确关联，不必重生成坐标或转换成 JSON。</p>
    <pre className="workspace-tree">{'工作目录/\n  patchvis.json\n  slides/A.svs\n  coordinates/mpp_0p500.h5\n  patches/001.png  （可选）'}</pre>
    <section className="h5-workspace-guide"><h3>原始 H5 坐标工作区 · patchvis.json</h3><p><code>image_uid</code> 从上游 <code>slides.csv</code> 复制，必须与 H5 属性一致。路径相对工作目录；可引用现有深层目录，无需复制 WSI 或 H5。</p><pre>{JSON.stringify(h5WorkspaceTemplate, null, 2)}</pre><button type="button" onClick={() => download('patchvis.json', h5WorkspaceTemplate)}>下载 H5 工作区清单</button></section>
    <p className="workspace-format-rule">H5 中的 reference_mpp、reference_size 和 window_size_level0 决定物理尺度。例：原生 0.25 µm/px，参考 0.5 µm/px，输出 224 × 224 px，读取原图 448 × 448 px。</p>
    <p>使用坐标阶段已完成的 <code>mpp_*.h5</code>；特征、组织 mask 或预测结果 H5 不能混用。坐标系必须为 level-0 左上角像素。原 patch ID、组织比例和父尺度行索引随记录保留，不重新筛选组织。</p>
    <details className="workspace-json-guide"><summary>手写 JSON 坐标与独立图片格式</summary><div className="workspace-format-files">
      <section><h3>工作区清单 · patchvis.json</h3><p>没有独立图片时，删除 <code>image_sets</code>。JSON 倍率方式中，扫描倍率可由 Slide 元数据提供；显式示例 40 需按真实数据修改。</p><pre>{JSON.stringify(workspaceTemplate, null, 2)}</pre><button type="button" onClick={() => download('patchvis.json', workspaceTemplate)}>下载 JSON 工作区清单</button></section>
      <section><h3>坐标文件 · A.20x.json</h3><p><code>x / y</code> 为原始 Slide 的 level-0 左上角像素坐标。手写 JSON 必须填写 <code>magnification</code> 和 <code>patch_size_px</code>。</p><pre>{JSON.stringify(coordinateTemplate, null, 2)}</pre><button type="button" onClick={() => download('A.20x.json', coordinateTemplate)}>下载 JSON 坐标模板</button></section>
    </div></details>
    <p className="small muted">在所属服务上准备目录后，选择“新建工作区”。已有工作区添加清单后可“重新扫描”。示例 UID 和路径需替换为实际数据；只看独立图片时可仅提供 image_sets。</p>
  </div>;
}
export function PatchWorkspaceFormatModal({ close }: { close: () => void }) {
  return <Modal title="Slide 与坐标工作区格式" close={close} wide><PatchWorkspaceFormat /></Modal>;
}
