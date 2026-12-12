# Slide 浏览器加载优化（2026-11-10）

用户反馈首次打开及放大后加载缓慢。本次针对当前工作区已经上传的真实大切片测量和修复，没有重新上传、重采样或修改原件。原工作区及其视图未用于基准写入；浏览器测量使用新建工作区引用同一文件。

## 实际输入与测量口径

- 原图70984×46885像素，172,813,729 bytes，4个原生层级；下采样1、4.000042658、16.001754956、32.003509911。
- Windows 11，本机24逻辑CPU、31.14 GiB RAM；OpenSlide4.0.1 / openslide-python1.4.7 / Pillow12.3.0；与初次验收环境一致。
- 浏览器：Chromium headless，1440×1000，直接访问同一Uvicorn服务的生产页面8000。首次打开从页面导航开始；每次放大点击同一按钮；连续两次放大后重开，恢复相同放大视野。
- “请求稳定”定义为最后一个图块请求完成后至少400 ms无在途图块请求，再等待两个渲染帧。它是可复现的稳定代理值，不等同于真人前台视觉计时。首图块响应不是第一帧像素出现的精确时间。
- 优化前、最终优化后分别新建工作区和资源引用，因此首次打开使用新的派生缓存键，不会把前一轮生成的编码图块当作冷读。OS文件缓存未清空，不能把这些数字解释为冷磁盘读取。
- 当前缓存已有约2000张图，原生微基准也固定创建2000个现存缓存文件。没有用空缓存目录掩盖目录规模导致的问题。

## 同一真实切片，浏览器前后对比

| 操作 | 优化前请求稳定 | 最终优化后 | 加速约 |
|---|---:|---:|---:|
| 首次打开 | 4.402 s | 1.447 s | 3.0× |
| 第一次放大 | 6.336 s | 1.636 s | 3.9× |
| 第二次放大 | 13.515 s | 4.683 s | 2.9× |
| 缓存后重开、恢复放大视野 | 3.500 s | 2.816 s | 1.2× |

同阶段图块数量分别为24、35、60、96，优化前后相同；没有通过少请求一档分辨率制造加速。

| 操作 | 图块响应p95：优化前 | 最终优化后 |
|---|---:|---:|
| 首次打开 | 3211.608 ms | 316.228 ms |
| 第一次放大 | 4893.735 ms | 111.599 ms |
| 第二次放大 | 11362.602 ms | 246.874 ms |
| 缓存后重开 | 44.190 ms | 69.702 ms |

缓存重开单图块p95本轮没有改善，整体稳定时间略缩短；本记录保留这个结果。首次打开首图块响应585.407→316.621 ms。更深放大仍会读取较大的原生区域，不能承诺所有倍率/格式瞬时清晰。

原始结果：[优化前](../reports/slide-browser-before.json)、[最终优化后](../reports/slide-browser-final.json)。两轮均无页面异常和图块HTTP错误。中间单句柄版本保存在slide-browser-after.json，用于说明为何随后增加原生句柄池，不作为最终成绩。

## 发现的瓶颈与实现

1. **每个新图块都扫描并排序整个缓存目录。** 2000个文件时，首个图块357.412 ms中295 ms用于cache.put，调用stat约4000次。改为启动时建立一次索引，运行时以OrderedDict维护LRU和字节计数，不在每次写入时遍历目录；增加32 MiB编码图像内存LRU。磁盘缓存保持256 MiB和临时文件原子更名。
2. **ICC转换重复建立。** 每个图块约20 ms用于构造相同LittleCMS转换。改为每个独占句柄复用转换，按不同输入profile/模式区分、限制最多4个；输出仍为原srgb-v1、白色透明背景，JPEG质量90不变。
3. **同一切片只有一个句柄，原生解码串行。** 使用每张原生slide最多4个、读取器总计8个的句柄池；每个实例仍独占、关闭与读取互斥、错误或版本变更时移出。Pillow整图回退不复制成多句柄。共享128 MiB OpenSlide解码缓存；颜色转换结束后释放原生句柄，让独立RGB缓冲区并行缩放/编码，编码后再次检查文件版本。
4. **同一图块被导航器、主视图或worker重复生成。** 用完整资源版本、区域/配方/输出参数的缓存键合并在途请求；失败会解除合并状态，下一次允许重试。每个等待者仍独立检查来源与版本。
5. **浏览器图像一律no-store，默认请求队列没有明确上限。** GET图像/描述采用private、max-age=0、must-revalidate和ETag；即便304也先执行认证及当前资源检查。主视图4个请求、导航器1个；服务4个读取槽位+16等待，独立批处理worker不占交互队列。
6. **显示就绪只看DZI open。** DZI只代表元数据打开；现在必须有主视图图块实际被绘制才显示就绪，概览出现后用“细化slide”表示正在补齐清晰层。保持渐进显示，去掉100 ms淡入，保留minPixelRatio=.5；视口保存不重建viewer/navigator/解码缓存。瞬时失败最多重试2次，间隔500 ms，过期响应仍受完整身份保护。

在本机原生微基准中，缓存索引/ICC等优化让23个未缓存高倍率图块的批次7.163 s降到约0.397 s（中间版本）。发现DZI13层仍有原生读取排队后，在完全相同的13层微基准中，23个图块从2.912 s降到0.989 s。它们是不同负载，不能把两项串联成一个总加速倍数。

该切片的DZI13目标下采样16，而原生层为16.001754956，遵循现有“不低于目标分辨率”规则会选择约4倍的层，读取1024×1024再输出256×256。本次保留此采样语义，通过并行与缓存提速，没有用近似层级替换精确规则。

## 参考的成熟实现

- [OpenSlide Python官方deepzoom_multiserver](https://raw.githubusercontent.com/openslide/openslide-python/main/examples/deepzoom/deepzoom_multiserver.py)：句柄LRU、共享128 MiB OpenSlideCache、每张slide复用ICC转换、线程化图块服务。参考其缓存与转换复用；没有直接采用其JPEG质量75或limit_bounds=True，PatchVis仍使用原质量90、完整原点。
- [OpenSeadragon选项文档](https://openseadragon.github.io/docs/OpenSeadragon.html)：明确加载并发、缓存数量、渐进显示、重试。实际实现以项目安装的5.0.1源码为准；该版本不含loadDestinationTilesOnAnimation，未添加无效选项。导航器创建独立loader/cache，需要单独配置。
- [TissUUmaps架构](https://tissuumaps.github.io/docs/development/code-architecture)：复用OpenSeadragon、按需数据缓存、共享在途加载、放弃被新状态取代的结果；该文档没有给出可直接照搬的图块并发参数。
- [large_image缓存模块](https://raw.githubusercontent.com/girder/large_image/master/large_image/cache_util/__init__.py)：区分实例缓存与图块缓存并限制容量；未引入其Redis/MemCache等额外依赖。

以上为软件实现资料核对，不是引用其性能作为PatchVis的实测结果。

## 验证与复现

新增后端回归覆盖O(1)缓存操作、内存/磁盘容量和LRU、源文件变更时拒绝304、认证不能被条件请求绕过、并发请求合并/失败重试、ICC转换复用、共享原生缓存、每实例独占/多实例并行、编码后版本改变丢弃。

新增前端测试覆盖有限并发、导航器限制、真实绘制就绪、渐进细化、请求重试、旧回调丢弃、视口保存不销毁viewer；浏览器测试实际注入503并验证恢复、重复缩放复用已解码图块、无额外DZI重开或patch生成。

完整回归使用scripts/check.py和npm test:e2e；实际TCP资源链路使用scripts/live_smoke.py。准确计数见当前[验收记录](verification.md)及reports中的JUnit。

复现浏览器基准需API8000运行且已构建frontend/dist。脚本会选当前本地已登记的最大slide，新建独立工作区引用原件；不修改原始工作区：

```bash
node scripts/slide_browser_benchmark.cjs --output reports/slide-browser-rerun.json --base http://127.0.0.1:8000 --fresh
```

原生读图与缓存微基准使用临时目录，结束自动清理：

```bash
.venv/Scripts/python -I scripts/slide_io_benchmark.py --output reports/slide-io-rerun.json
```

```bash
.venv/Scripts/python -I scripts/slide_io_benchmark.py --output reports/slide-level13-rerun.json --dzi-level 13
```

没有重新导入已有patch，没有生成默认切块，没有修改原图、坐标、像素版本或位置绑定。服务已加载新版；页面刷新后可使用新前端。该目录无Git仓库，本轮没有提交或推送。
