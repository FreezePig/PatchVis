# 允许目录配置文件与管理接口

允许目录由每个 PatchVis 后端各自管理。当前 server211 已改为从独立 JSON 文件读取授权，后端启动命令只引用配置文件名，不再逐个传入数据目录。

## 打开文件和工作区

在界面中先选来源，再选「打开文件」或「打开工作区」。服务会自动复用或创建对应目录的工作区。普通用户只需具备该服务的访问权限，已有授权范围内无需管理令牌。浏览和打开都在所选服务上执行，服务器不能通过本机选择窗口增加可访问的目录。

- `GET /api/v1/filesystem/inputs` 列出可用根目录。提供绝对目录 `path` 后可逐层浏览子目录、WSI 和 H5。
- `POST /api/v1/workspaces/open` 只接受已授权的绝对路径。选择跨目录文件时，所有文件必须位于同一个已允许的根目录内。撤销授权后，已有工作区或历史记录不能恢复访问。
- 受管后端的允许目录由下文的配置文件或管理接口维护。可在授权范围内逐级点选目录和文件，无需输入路径。

## Windows 本机临时授权

在带桌面的 Windows 上启动本机服务，用回环地址访问并选择本机来源。若服务报告 `native_picker: true`，点「打开文件」会直接弹出系统文件选择框，可选一张 WSI 和同一文件夹中的多个 H5，也可只选 WSI。点「打开工作区」会直接弹出系统文件夹选择框。

直接运行 `python -m patchvis` 或通过 [隧道脚本](../scripts/remote_slide_tunnel.py) 的 `--client` 启动本机客户端，都遵循相同的授权规则。隧道脚本的 `--config` 指向连接配置，本机客户端仍使用该文件旁的 `client-data` 保存工作区。通过隧道脚本启动且未指定本机目录策略时，默认允许浏览项目根目录。选择远程来源时只能浏览该服务授权的目录。

若目标尚未获授权，系统会再次显示将要开放的目录。授权范围是所选文件夹或所选文件的直接父目录，包含全部子目录。确认后，同一本机服务的所有客户端都能浏览和读取该范围内的数据，也能另存 H5。请先核对目录，尤其是同目录存有其他数据时。取消选择或拒绝确认不会增加权限。后端拒绝为整块盘的根目录、链接或重解析点添加新授权。

临时授权只保存在当前后端进程内。查询允许目录时，`source` 变为 `session`，`revision` 随新增授权递增。关闭后端即失效，管理配置文件和 SQLite 授权列表保持原样。工作区和坐标草稿仍会保存，重启后可再次通过系统窗口授权原目录。

只有未配置访问令牌、管理员令牌、配置文件、显式允许目录（含 `--allow-root` 和 `PATCHVIS_ALLOWED_ROOTS`）或已有 SQLite 目录策略的 Windows 本机命令行服务支持此入口。使用服务代理、非本机请求、无桌面或缺少 Tk 时，仍可在授权范围内浏览。开发前端的 Vite 代理保留浏览器的 Host，使本机同源检查与生产页面一致。

`POST /api/v1/filesystem/pick` 仅接受选择类型，所有路径都来自系统窗口。接口会核对回环客户端、Host 和同源 Origin，并拒绝远程服务代理。系统窗口忙时请完成已有选择，对话框超时或不可用时可改用目录列表。详见[接口说明](api-contract.md)。

## server211 当前配置

真正生效的文件位于服务器：

```text
/root/PatchVis-slide-test-20261112_105027/control/allowed-roots.json
```

当前内容：

```json
{
  "allowed_roots": [
    "/root/LungWSI"
  ],
  "revision": 0
}
```

之后只需编辑这个文件中的 `allowed_roots` 数组，填写该后端主机上的真实绝对目录。允许某个目录，也允许其子目录，因此当前范围包括 CLWD 和 CPTAC。`revision` 为接口并发修改使用的版本，手工编辑时保留即可。

直接编辑文件后，**重启所属 PatchVis 后端生效**。管理员接口修改时则会原子回写同一个文件并立即生效。不要同时用编辑器和接口修改；如果接口发现文件已经被手工改过，会返回409 `allowed_roots_file_changed`，要求重启加载，避免覆盖手工改动。

本地的 [.patchvis-remote/control/allowed-roots.json](../.patchvis-remote/control/allowed-roots.json) 是配置副本，单独修改本地副本不会自动同步到服务器。`control/service.json` 和本地 `deployment.json` 只通过 `config_file` 指向这个文件，不再包含另一份 `allowed_roots` 授权列表。

## 后端如何引用文件

一般启动方式：

```bash
python -m patchvis --config /absolute/path/allowed-roots.json
```

也可设置 `PATCHVIS_CONFIG` 为文件名。配置文件模式下不再把允许目录放入启动参数或 `PATCHVIS_ALLOWED_ROOTS`；显式 `--config` 与 `--allow-root` 不能混用。

server211 的监督器实际传入的是：

```text
--config /root/PatchVis-slide-test-20261112_105027/control/allowed-roots.json
```

已核对 `/proc/<API PID>/cmdline`，命令中不存在 `--allow-root`，也不存在 `/root/LungWSI` 这个数据根目录参数。其他启动参数仍保留监听地址、端口和服务状态目录。

文件必须是UTF-8 JSON，只有 `allowed_roots` 和可选的 `revision` 字段；最多64个路径，路径必须绝对、不能含 `..`。Windows可以使用 `C:/slides` 这样的路径。请填写真实目录路径；根目录被替换为符号链接或junction时不会自动授权其新目标。

`allowed_roots: []` 表示关闭外部目录授权，不会退回当前工作目录。文件缺失、格式错误或字段无效时拒绝启动，不使用数据库旧值或更宽的默认目录兜底。暂时不可用的挂载根目录会保留在配置中，但目录浏览不能使用它。

## 查询与在线修改

普通服务认证可查询：

```http
GET /api/v1/filesystem/allowed-roots
```

server211 当前返回：

```json
{
  "roots": ["/root/LungWSI"],
  "revision": 0,
  "source": "file",
  "management_enabled": false
}
```

`source: file` 表示配置文件是实际来源。内部用于受管上传的 data-dir 不会自动成为用户可浏览的根目录。原有 `GET /api/v1/filesystem/directories` 仍负责逐级浏览允许范围内的文件夹。

管理员接口已保留：

| 方法与路径 | 用途 |
|---|---|
| `GET /api/v1/admin/filesystem/allowed-roots` | 管理员读取配置与revision |
| `PUT /api/v1/admin/filesystem/allowed-roots` | 用完整列表替换并写回配置文件 |

管理接口需要后端预先配置独立的 `PATCHVIS_ADMIN_TOKEN`，且不能与普通 `PATCHVIS_API_TOKEN` 相同。当前 server211 没有启用管理员令牌，所以查询返回 `management_enabled: false`；手工维护配置文件不依赖这个令牌。首次启用或轮换令牌需重启后端。

接口使用显式管理员 Bearer 认证，不接受普通服务令牌或登录Cookie来修改权限。新版本 `/docs` 声明了 `PatchVisAdmin` 认证，可在 Authorize 中配置后调用。

修改请求示例：

```json
{
  "roots": ["/root/LungWSI", "/data/additional-slides"],
  "expected_revision": 0
}
```

请使用GET实际返回的revision；过期版本返回409 `allowed_roots_conflict`。PUT是完整替换，不是追加。接口会验证目录已存在、可读取，规范化真实路径并去重；成功后先原子写入配置文件，再切换运行时配置。文件不可写时返回503 `configuration_write_failed`，不发布新授权。后端进程需要对配置文件所在目录拥有原子替换权限。

远端调用使用后端HTTPS地址或SSH隧道的 `http://127.0.0.1:18011`。8003普通服务代理使用保存的服务令牌，不代传浏览器管理员凭据，因此不能借普通连接提升为管理员。

## 数据与兼容性

文件模式以该文件为唯一授权来源，忽略SQLite中旧的目录列表，在线修改也不再另存一份数据库授权。工作区快照不携带该配置或管理员令牌。普通图像读取使用内存中的不可变配置快照，不会为每个图块读取JSON文件，也不会等待管理员文件写入锁。

移除目录不删除原件、工作区或资源记录；后续浏览、注册、扫描与图像读取按新范围校验，暖缓存和304也不能绕过。已有操作可能已经通过先前校验，扫描后续文件可能报告失去授权；接口不强行终止原生读操作。新增根目录不会自动扫描所有数据。打开目录或重新扫描只登记该目录的直属 WSI，单独打开文件跳过扫描。

未配置文件的旧版程序化调用、开发fixture和历史部署仍兼容启动目录与SQLite保存模式；server211已使用文件模式，不再依赖这些兼容入口。

## 验证与运行记录

- 后端全量 **286通过、1跳过**，109.27秒；专项45通过、1跳过，Ruff通过。跳过项为Windows符号链接权限，junction边界测试通过。
- 独立服务实际验证了管理员接口修改文件、重启后从同一文件恢复配置。
- server211 已部署并重启；服务身份、`/root/LungWSI`范围和原件保持一致，数据库完整性检查ok，CPTAC-LSCC扫描仍为1083/1083、失败0。
- 从本地8003代理读取CPTAC-LSCC目录返回200，实际图块返回200，24349字节，末次约17ms（服务端7.97ms）。这是连通性检查，不是新的整页性能基准。
- 远端备份：`/root/PatchVis-slide-test-20261112_105027/control/directory-config-before-20261114_101743/`。
- 远端记录：部署目录下 `logs/directory-config-release-20261114.json`。
- API screen：`server211_patchvis_20261112_105027`；监督器状态与stdout/stderr仍在 `logs/service.status.json`、`logs/service.stdout.log`、`logs/service.stderr.log`。

证据：[完整回归](../reports/allowed-roots-file-backend-tests.xml)、[配置文件部署记录](../reports/server211-directory-config-20261114.json)。
