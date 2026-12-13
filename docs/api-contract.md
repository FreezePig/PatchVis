# PatchVis HTTP contract

The coordinate workbench uses the service, directory, image and coordinate routes below. The project retains the original catalog, import, job, view-state and snapshot endpoints as compatibility APIs. The running service exposes `/docs` and `/openapi.json`. The repository also includes an [OpenAPI snapshot](openapi.json).

GET image/DZI responses use `Cache-Control: private, max-age=0, must-revalidate`, a strong ETag, and `Vary: Cookie, Authorization`. Matching `If-None-Match` may return304 only after current authentication and resource-version checks; POST image responses remain no-store. No immutable caching bypasses changed or unavailable resources.

All endpoints below use `/api/v1`. JSON errors have `{error:{code,message,retryable,resource_ref}}`. IDs are opaque strings. Workspace resource routes are scoped under `/workspaces/{wid}`. Operation and job status use their respective IDs. Encode individual path components in clients.

## Service and directory workspaces

`GET /service` uses ordinary service authentication (Bearer or local HttpOnly session) and returns `{status,service_id,name,capabilities}`. The workbench uses `direct_open` to offer the file and directory entry points and `native_picker` to show the Windows dialog actions on the local service. It checks `coordinate_collections`, `coordinate_collection_delete` and `native_coordinate_split` to enable its workflows. Directory and format capabilities also include `directory_browser`, `directory_workspaces`, `patch_workspaces`, `pathodynamics_h5` and `slide_extensions`. `service_id` persists across restarts. `name` defaults to `PatchVis` and is configurable with `PATCHVIS_SERVICE_NAME`. `/health` remains public.

### Open a file or directory

- `GET /filesystem/inputs` returns the allowed roots with empty `directories` and `files` lists. Adding `?path=<absolute-directory>` returns the directory listing below plus `files:[{name,path,kind}]`. The absolute paths belong to the selected service. The kind is `slide` for supported WSI extensions and `h5` for `.h5` or `.hdf5`, case-insensitive.
- `POST /workspaces/open` accepts exactly one of `{directory:string}` and `{wsi:string,h5:string[]}`. Use an empty `h5` array for a slide alone. All paths must be absolute, readable, free of traversal and under one allowed root. The service rejects links to other paths, unsupported file types and repeated H5 paths. File opens use the closest common directory, so a WSI and its H5 files may be in sibling directories.
- The response is HTTP 200 `{workspace:WorkspaceRecord,wsi:string|null,h5:string[]}`. The first ready workspace bound to the canonical directory is reused. Otherwise the service creates one named after the directory. Lookup and creation share a transaction. Opening a directory returns `wsi:null,h5:[]` and schedules a scan of its immediate WSI files. The client can then check for a root `patchvis.json` and request coordinate discovery.
- Opening files returns workspace-relative locators with forward slashes and preserves H5 order. It skips discovery and manifest processing. Register a slide alone with `POST /workspaces/{wid}/sources/workspace-directory/resources` and `{kind:"slide",relative_locator:wsi}`, or pass the locators to `POST /workspaces/{wid}/coordinate-collections/open`. These operations perform the actual WSI decoding and H5 validation.
- `POST /filesystem/pick` accepts only `{kind:"files"}` or `{kind:"directory"}` and no query parameters. It returns the same open result or JSON `null` if the user cancels either dialog. The OS supplies all paths. A file selection must contain exactly one WSI and any H5 files in the same folder. When the folder lies outside existing grants, an additional OS dialog requests permission for the selected directory or the files' immediate parent and its descendants. No drive root or reparse point can receive a new grant.
- The native picker requires the Windows desktop CLI on loopback, a local peer and host, and a matching browser Origin on POST. An explicit root list, a configuration file, saved policy, service or admin token, or a proxied request disables it. Concurrent dialog requests return 409 `busy_retryable`. UI failure or timeout returns 503 `picker_unavailable`. The directory browser remains available under the existing grants.

### Directory browsing, scans and compatibility

Clients without `direct_open` support can keep using the named directory API. When a service lacks this capability, the workbench opens a directory through that API before browsing files in it. Existing workspace IDs and coordinate drafts remain valid.

- `GET /filesystem/directories` -> `{path:null,parent:null,roots:[{name,path}],directories:[]}`. Only explicitly configured allowed roots are offered; the automatically appended internal data directory is not an extra browsing root.
- `GET /filesystem/directories?path=<absolute-directory>` -> `{path,parent,roots,directories:[{name,path}]}`. Paths are absolute and canonical on the host OS. Parent navigation stops at the allowed-root boundary. Missing, relative, file and out-of-root paths are rejected; symlink targets must also remain within the configured roots. Dot directories, node_modules, virtual environments and Python caches are hidden. An oversized directory returns `directory_limit` rather than a partial listing.
- `POST /workspaces/from-directory` body `{name,directory}` -> HTTP 201 `{workspace,source,discovery}`. Both fields are required. The filesystem source has fixed ID `workspace-directory`. A bounded background scan registers WSI files directly under the workspace root. The browser checks for `patchvis.json` and calls the coordinate discovery route separately. [Workspace input protocol](patch-workspace-format.md)
- `GET /workspaces/{wid}/discovery` -> `DirectoryScan`: `{job_id:string|null,state:"idle"|"queued"|"running"|"completed"|"failed"|"interrupted",processed,registered,failed,total:number|null,errors:[{relative_locator,code,message}],current_file?:string}`. A legacy workspace without a scan returns `idle`, null job_id, zero counts/total and an empty errors array. During enumeration/queueing total may be null. Resource lists become readable after each successful registration.
- `POST /workspaces/{wid}/discovery` -> HTTP 202 `DirectoryScan`. Explicitly rescans a connected directory workspace; an active job is reused. A new rescan receives a new job ID and keeps existing resource IDs and historical versions. Ordinary legacy workspaces without a bound directory source return `directory_workspace_required`.

Scans inspect OpenSlide metadata and validate resource versions before registration. Corrupt or unsupported files are reported while later candidates continue. Defaults include one discovery worker, 32 active or queued scans, 5,000 slide candidates, 100,000 directory entries and a bounded error list. Scan results persist in SQLite. Startup marks queued or running directory scans `interrupted`. Legacy scan records can retain an `input_format` and prior import-job metadata.

## Coordinate collections and operations

`GET /workspaces/{wid}/coordinate-files?path=<relative-directory>` browses directories, WSI/H5 candidates and the root `patchvis.json` within a directory workspace. Returned locators are workspace-relative.

The following paths are relative to `/workspaces/{wid}/coordinate-collections`.

| Method and path | Behavior |
|---|---|
| `GET` on the collection root, `GET /{cid}` | List coordinate drafts or fetch one summary with its WSI version, row count, physical attributes, warnings and Undo state. |
| `POST /open` | Open one `wsi` and one or more paths in `h5`. `anomaly_policy` accepts `skip` (default) or `keep`. |
| `POST /discover` | Read workspace-root `patchvis.json` and open paired WSI/H5 files. Accepts the same `anomaly_policy`. |
| `POST /split` | Generate a draft from `slide_ref`, `native_level`, `reference_size` and `tissue_threshold`. Optional `roi`, `stride` or `overlap`, and `native_mpp` configure range, spacing and calibration. |
| `GET /{cid}/rows`, `GET /{cid}/rows/{pid}` | Read active rows by `offset` and `limit`, or fetch one stable `patch_id`. |
| `GET /{cid}/rows/{pid}/image` | Read the reference-size PNG, with optional `max_size` for a preview. A retained geometry anomaly blocks the full image. |
| `POST /{cid}/rows`, `POST /{cid}/delete` | Add `{x,y}` in level-0 pixels or delete active rows by string `ids`. |
| `POST /{cid}/undo`, `POST /{cid}/close-session` | Undo one add/delete or clear session Undo history. |
| `DELETE /{cid}` | Delete the draft and its coordinate rows. |
| `POST /{cid}/export` | Export `filename` with opt-in `save`, `skip_anomalies`, `extended` and `parents`. `save` writes a new file at the workspace root. |

Open, discover, split and export return HTTP 202 with `operation_id` and progress. Poll `GET /coordinate-operations/{oid}` for `queued`, `running`, `completed`, `failed` or `cancelled`. `POST /coordinate-operations/{oid}/cancel` requests cooperative cancellation. A completed download export returns a `download_url` for the one-use `GET /coordinate-operations/{oid}/download` endpoint. Coordinate rows synchronize through SQLite and use string patch IDs. The H5 representation and export options are described in the [H5 contract](pathodynamics-coordinate-input.md).

## Allowed directory administration

- `GET /filesystem/allowed-roots` uses ordinary service authentication and returns `{roots:string[],revision:number,source:"startup"|"saved"|"file"|"session",management_enabled:boolean}`. After native confirmation, `session` includes the additional roots available to all clients of this backend process. Restarting drops those grants while retaining workspace metadata. Internal data-dir access for managed uploads is not included in the browsing grants. Responses use `Cache-Control: no-store`.
- `GET /admin/filesystem/allowed-roots` returns the same configuration using administrator Bearer authentication.
- `PUT /admin/filesystem/allowed-roots` accepts strict `{roots:string[],expected_revision:number}` and replaces the entire list. At most64 existing readable absolute directories; paths are canonicalized and deduplicated. An empty list disables external filesystem grants. With a JSON configuration file, success atomically writes that same file, increments revision, and publishes the new runtime policy without restarting. Without file configuration, the legacy mode persists to this service's SQLite settings. External file edits return409 `allowed_roots_file_changed` rather than being overwritten; an unwritable file returns503 `configuration_write_failed` without publishing a new policy. A stale revision returns409 `allowed_roots_conflict`; invalid or unreadable paths leave the current policy unchanged.

`PATCHVIS_ADMIN_TOKEN` must be configured and differ from the ordinary `PATCHVIS_API_TOKEN`. Administrator routes require an explicit administrator Bearer token, even for a loopback service without ordinary auth. They do not accept the ordinary session Cookie. Unconfigured administration returns403 `admin_not_configured`; missing/wrong/ordinary credentials return401 `admin_authentication_required`. OpenAPI documents the `PatchVisAdmin` HTTP Bearer security scheme. The ordinary service proxy keeps using its saved service token and cannot elevate to administrator access.

`--config <JSON file>` (or `PATCHVIS_CONFIG`) selects file mode: `{"allowed_roots":[absolute paths],"revision":0}` is the sole authority, including after restarts, and legacy SQLite grants are ignored. Missing/invalid files fail startup; an empty list remains empty. Direct file edits take effect after restarting, whereas administrator updates atomically write and publish the file. The CLI does not accept both `--config` and `--allow-root`. Only without a file does the legacy saved-SQLite/startup-flags/environment/current-directory precedence remain available. Grants belong to a service rather than a workspace and are not exported in workspace snapshots. Removing a grant retains metadata/originals but prevents subsequent filesystem guards from returning images, including warm-cache/304 reads; in-flight operations may already have passed their check. New roots do not automatically start scans. Details and examples: [allowed directories](allowed-directories.md).

## Service connections and same-origin proxy

- `GET /servers` -> `{items:[{server_id:"local",name:"本地",kind:"local"},{server_id,name,kind:"remote",endpoint,service_id}]}`. The local entry is built in; it cannot become a remote connection. Tokens are never returned. Existing patchvis sources are copied into connection records without changing the sources: normalized endpoint/service identity deduplicates connections and a `server211·workspace` source name becomes `server211`.
- `POST /servers` body `{name,endpoint,token}` -> HTTP 201 public remote connection. `/service` must authenticate and advertise directory browsing/workspaces before saving. Empty tokens support unprotected services. Re-adding the same endpoint/service updates that connection without creating duplicates; an endpoint already bound to another identity returns `provider_changed`.
- `PUT /servers/{server_id}` body `{name?,endpoint?,token?}` -> public remote connection. Omitted fields retain their values; null fields are rejected. Even a name-only or empty update reconnects and verifies the current service identity. A changed identity returns `provider_changed` and leaves the saved connection untouched.
- `GET|POST|PUT|DELETE|HEAD|PATCH /servers/{server_id}/proxy/{rest}` forwards to the saved endpoint's `/api/v1/{rest}`. Local clients use `/api/v1`; remote clients use `/api/v1/servers/<server_id>/proxy`. Proxying the built-in local record is rejected. Migrated connections are capability/identity verified before their first proxy request. Every POST/PUT/DELETE/PATCH rechecks `/service` against the saved service_id before forwarding; rebuilding an endpoint with the same token and a different service identity returns `provider_changed` without sending the write. GET/HEAD tile traffic does not add a handshake per request.

All connection/proxy routes obey ordinary local service authentication. Connection tokens stay in local SQLite and outgoing Bearer headers; they never enter URLs, public connection responses or portable workspace snapshots. Endpoints require HTTPS, with HTTP permitted only for literal loopback IP addresses. An endpoint may include a deployment prefix and/or end with `/api/v1`; the latter suffix is normalized away. Embedded credentials, query/fragment, redirects, escaped/traversing endpoint paths, arbitrary proxy URLs, nested `/servers` routes, `/filesystem/pick` and proxy path traversal are rejected. Outbound HTTP has `trust_env=False` and redirects disabled.

The proxy forwards query bytes, request/upload bodies, selected content/conditional/range headers, and the saved target Bearer token. Browser Cookie, Authorization, Origin and forwarding headers are not sent to the target. JSON, XML/DZI, images, ETag, 304 and HEAD responses preserve their semantics; only an allowlist of response headers is relayed, excluding Set-Cookie and authentication headers. Streaming responses close the upstream on completion, disconnect, cancellation and failure. Unreachable/timeout/redirect failures before response headers produce `remote_unavailable` (502), `remote_timeout` (504), or `remote_redirect_disallowed` (502); a failure after headers closes the stream. Upstream connection capacity is bounded to 32 with pool/connect timeouts. This service proxy explicitly enables remote workspace writes and does not alter the existing read-only resources connector.

## Workspace and sources

- `GET /health` -> `{status,service_id,versions}`.
- `GET /workspaces` -> `{items:[Workspace]}`; `GET /workspaces/{wid}` -> Workspace. Workspace includes `workspace_id,name,owner_service_id,state,original_workspace_id` and optional `directory,directory_source_id,input_format` (null for legacy workspaces; Patch directory inputs use `input_format:"patchvis-workspace/1.0"`). A directory path reflects the bound filesystem source and is not included in portable snapshots.
- `POST /workspaces` body `{name}` -> workspace. This low-level endpoint remains available for tests and migration. The workbench uses `/workspaces/open` or `/filesystem/pick` on current services and falls back to `/workspaces/from-directory` on older ones.
- `GET /workspaces/{wid}/collections` -> `{items:[{collection_id,name,patch_count}]}`.
- `POST /workspaces/{wid}/collections` body `{name,collection_id?}` -> collection.
- `GET /workspaces/{wid}/sources` -> `{items:[{source_id,name,kind,connected,root_alias?,provider_service_id?}]}` (no credentials).
- `POST /workspaces/{wid}/sources` body filesystem `{name,kind:"filesystem",root_path,source_id?}` or remote `{name,kind:"patchvis",endpoint,token?,source_id?}` -> source. Local paths must be below configured allowed roots.
- `PUT /workspaces/{wid}/sources/{sid}` body `{root_path?}` or `{endpoint,token?}` rebinds; remote provider identity must match.
- `GET /workspaces/{wid}/sources/{sid}/resources` -> `{items:[{kind,source_id,slide_id?|asset_id?,content_version,relative_locator,metadata,version_strength}]}`.
- `POST /workspaces/{wid}/sources/{sid}/resources` body `{kind:"slide"|"asset",relative_locator}` registers local resource. Remote discovery registers from the read-only provider automatically.
- `POST /workspaces/{wid}/sources/{sid}/discover` -> `{items,errors}`; explicit bounded discovery registers resources only, creates no patches.
- `POST /session` body `{token}` -> HttpOnly SameSite session for same-origin page/image authentication. Bearer remains required for read-only provider calls.
- `POST /workspaces/{wid}/uploads?kind=asset|slide` multipart `file` -> resource in a managed source, persisted on server.

## Images and browsing

- `GET /workspaces/{wid}/sources/{sid}/slides/{rid}` -> resource including metadata (`dimensions_l0`, `native_levels`).
- `GET /workspaces/{wid}/sources/{sid}/slides/{rid}/versions/{version}/metadata` -> resource with `display_name` and metadata (`objective_power`, `mpp_x`, `mpp_y`, `calibration_version`). Missing native calibration is null, never inferred. Legacy registered resources are enriched once without changing content_version. Uploaded resources preserve original display_name independently of their managed locator.
- `GET /workspaces/{wid}/sources/{sid}/slides/{rid}/versions/{version}/thumbnail` -> PNG.
- `GET /workspaces/{wid}/sources/{sid}/slides/{rid}/versions/{version}/zoom.dzi` and corresponding `zoom_files/{level}/{column}_{row}.jpeg` are standard DZI, full slide origin.
- `POST /workspaces/{wid}/regions` body `{slide_ref,geometry_l0,sampling:{output_size_px:[w,h]}}` -> PNG.
- `POST /workspaces/{wid}/patches/query` body `{collection_id?,search?,metadata?:{key:value},offset?:0,limit?:100}` -> `{items:[patch],total,offset,limit}`. Stable order by external ID and patch ID.
- `GET /workspaces/{wid}/patches/{pid}` -> patch with fields `patch_id,collection_id,external_patch_id,current_pixel_version,current_binding,input_provenance,metadata,pixel,location,location_status,location_issues,context_eligible`. `pixel` is current immutable PixelVersion; `location` is current BindingRevision or null. `context_eligible` requires complete valid binding matching current pixel; resource reads can still report offline/changed.
- `GET /workspaces/{wid}/patches/{pid}/pixels/{version}/image?max_size=256` -> PNG (optional max_size, omit for original output size).
- `GET /workspaces/{wid}/patches/{pid}/context?binding_id=...&revision=...&pixel_version=...` -> `{slide_ref,geometry_l0,patch_to_slide_l0,dimensions_l0,thumbnail_url,region_url}`. Guarded server-side; context region is `.../context/image` with the same query identity. No requests or display when ineligible.
- `PUT /workspaces/{wid}/patches/{pid}/location` body `{expected_binding:null|{binding_id,revision},slide_ref,geometry_l0,patch_to_slide_l0?}` -> patch. Delete uses `DELETE` with JSON `{expected_binding:...}`. These operations never change pixel versions.
- `POST /workspaces/{wid}/patches/{pid}/pixel-versions` body `{expected_pixel_version,source:{type:"asset",asset_ref}|{type:"slide_region",slide_ref,geometry_l0},sampling?:{output_size_px:[w,h]},location?:{slide_ref,geometry_l0}}` -> patch. Location omitted clears current binding.

## Import and jobs

- `POST /workspaces/{wid}/imports` body is the example v1 manifest; collection auto-created if missing. -> `{job_id,...job}`. Preflight rejects duplicate IDs or same import ID with different content.
- `POST /workspaces/{wid}/imports/csv` JSON `{import_id,collection_id,kind,csv}` converts explicit flattened columns to the same legacy import manifest.
- `GET /workspaces/{wid}/jobs` -> `{items:[job]}`.
- `GET /jobs/{jid}` -> `{job_id,state,checkpoint,total,cancel_requested,result:{succeeded,skipped,conflict,failed},rows:[{external_patch_id,status,issues}],...}`.
- `POST /jobs/{jid}/cancel` -> job.
- `POST /jobs/{jid}/resume` body `{mode:"continue"|"retry_errors"}` -> job.
- `GET/PUT /workspaces/{wid}/view-state` -> arbitrary JSON object persisted independently (viewer_mode, selected_collection_id, selected_patch_id, slide_view, comparison IDs). `slide_view.paused:true` keeps the selected slide/reference/viewport but suppresses metadata and tile loading until explicit reload.
- `DELETE /cache` -> `{cleared:true}` clears the service's encoded image memory/disk/ETag caches. Optional `?include_native=true` also safely drains and clears native/Pillow handle caches and reconstructs the native decode cache without restarting the service; success returns `{cleared:true,native_cleared:true}`. Active-lease timeout or concurrent clearing returns a retryable 503. Existing requests may finish but cannot refill caches from an old clear epoch; other viewers may legitimately warm caches again. Authentication is required when the service is protected; no source files, business versions or workspace metadata are deleted.
- `POST /workspaces/{wid}/export` -> snapshot matching examples (download JSON).
- `POST /workspaces/import` body snapshot -> a NEW workspace, unavailable sources preserved. No imported jobs run.

## Read-only remote provider

`GET /resources/service` -> `{service_id}`; `GET /resources` -> `{items:[resource]}` where resource has provider-local `resource_id`, kind, version, metadata. `GET /resources/{rid}/metadata`, `/versions/{ver}/image`, `/versions/{ver}/thumbnail`, `/versions/{ver}/zoom.dzi`, `/versions/{ver}/zoom_files/{level}/{column}_{row}.jpeg`; `POST /resources/{rid}/versions/{ver}/region` read-only PNG. Configured bearer token required. Workspace gateway translates refs; never writes provider business metadata.

Registering the same canonical filesystem path and resource kind in another workspace reuses its provider resource ID through an indexed SQLite lookup. A one-time auxiliary-index migration uses existing registered rows without walking source directories or rewriting source/resource records. The provider list deduplicates physical paths, including pre-existing duplicate IDs; every previously registered provider ID remains addressable. Distinct paths retain distinct identities even if their bytes match. Historical resource versions and ordinary version guards remain intact. Opening a new directory workspace over an existing provider directory therefore does not double its read-only resource list.
