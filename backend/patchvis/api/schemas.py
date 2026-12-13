from typing import Annotated, Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from patchvis.domain.contracts import SlideRef, Geometry, Sampling


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class DirectoryWorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200, strict=True)
    directory: str = Field(min_length=1, strict=True)


class ServerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200, strict=True)
    endpoint: str = Field(min_length=1, max_length=2048, strict=True)
    token: str = Field(max_length=8192, strict=True, repr=False, json_schema_extra={"writeOnly": True})


class ServerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200, strict=True)
    endpoint: str | None = Field(default=None, min_length=1, max_length=2048, strict=True)
    token: str | None = Field(default=None, max_length=8192, strict=True, repr=False,
                              json_schema_extra={"writeOnly": True})


class WorkspaceRecord(BaseModel):
    workspace_id: str
    name: str
    owner_service_id: str
    state: str
    original_workspace_id: str | None = None
    directory: str | None = None
    directory_source_id: str | None = None
    input_format: Literal["patchvis-workspace/1.0"] | None = None


class DirectoryEntry(BaseModel):
    name: str
    path: str


class DirectoryListing(BaseModel):
    path: str | None
    parent: str | None
    roots: list[DirectoryEntry]
    directories: list[DirectoryEntry]


class InputFile(DirectoryEntry):
    kind: Literal["slide", "h5"]


class InputListing(DirectoryListing):
    files: list[InputFile]


InputPath = Annotated[str, Field(min_length=1, max_length=32767, strict=True)]


class OpenDirectory(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    directory: InputPath


class OpenFiles(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    wsi: InputPath
    h5: list[InputPath] = Field(max_length=5000)


class PickInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["files", "directory"]


class OpenResult(BaseModel):
    workspace: WorkspaceRecord
    wsi: str | None
    h5: list[str]


class AllowedRootsRecord(BaseModel):
    roots: list[str]
    revision: int = Field(ge=0)
    source: Literal["startup", "saved", "file", "session"]
    management_enabled: bool


class AllowedRootsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roots: list[Annotated[str, Field(min_length=1, max_length=4096, strict=True)]] = Field(max_length=64, strict=True)
    expected_revision: int = Field(ge=0, strict=True)


class DirectoryScanError(BaseModel):
    relative_locator: str
    code: str
    message: str


class DirectoryPatchJob(BaseModel):
    job_id: str
    collection_id: str
    name: str
    kind: Literal["coordinates", "images"]
    total: int = Field(ge=0)
    magnification: float | None = None
    slide_name: str | None = None
    reference_mpp: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    source_format: Literal["pathodynamics-h5"] | None = None
    part: int | None = Field(default=None, ge=1)
    parts: int | None = Field(default=None, ge=1)


class DirectoryScan(BaseModel):
    job_id: str | None
    state: Literal["idle", "queued", "running", "completed", "failed", "interrupted"]
    processed: int = Field(ge=0)
    registered: int = Field(ge=0)
    failed: int = Field(ge=0)
    total: int | None = Field(ge=0)
    errors: list[DirectoryScanError]
    current_file: str | None = None
    input_format: Literal["patchvis-workspace/1.0"] | None = None
    coordinate_sets: int | None = Field(default=None, ge=0)
    image_sets: int | None = Field(default=None, ge=0)
    patch_jobs: list[DirectoryPatchJob] | None = None


class DirectorySource(BaseModel):
    input_format: Literal["patchvis-workspace/1.0"] | None = None
    source_id: str
    name: str
    kind: Literal["filesystem"]
    root_alias: str
    connected: bool


class DirectoryWorkspaceResult(BaseModel):
    workspace: WorkspaceRecord
    source: DirectorySource
    discovery: DirectoryScan


class ServiceCapabilities(BaseModel):
    directory_browser: bool
    directory_workspaces: bool
    direct_open: bool = False
    native_picker: bool = False
    patch_workspaces: bool
    pathodynamics_h5: bool = False
    coordinate_collections: bool = False
    coordinate_collection_delete: bool = False
    native_coordinate_split: bool = False
    slide_extensions: list[str]


class ServiceInfo(BaseModel):
    status: Literal["ok"]
    service_id: str
    name: str
    capabilities: ServiceCapabilities


class LocalServer(BaseModel):
    server_id: Literal["local"]
    name: str
    kind: Literal["local"]


class RemoteServer(BaseModel):
    server_id: str
    name: str
    kind: Literal["remote"]
    endpoint: str
    service_id: str


class Servers(BaseModel):
    items: list[LocalServer | RemoteServer]


class Query(BaseModel):
    collection_id: str | None = None
    search: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    offset: int = Field(default=0, ge=0, strict=True)
    limit: int = Field(default=100, ge=1, le=100, strict=True)


class RegionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slide_ref: SlideRef
    geometry_l0: Geometry
    sampling: Sampling


class ImportManifest(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: Literal["1.0"]
    workspace_id: str
    import_id: str = Field(min_length=1)
    collection_id: str = Field(min_length=1)
    kind: Literal["images", "coordinates"]
    items: list[dict] = Field(max_length=100_000)


class ProviderRegionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    geometry_l0: Geometry
    sampling: Sampling
    recipe: dict | None = None
    native_level: int | None = Field(default=None, ge=0, strict=True)
    max_size: int | None = Field(default=None, ge=1, le=4096, strict=True)


class ResumeRequest(BaseModel):
    mode: Literal["continue", "retry_errors"] = "continue"
