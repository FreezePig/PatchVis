export interface Workspace { workspace_id: string; name: string; owner_service_id: string; state: string; directory?: string | null; directory_source_id?: string | null; input_format?: 'patchvis-workspace/1.0' | null }
export interface Collection { collection_id: string; name: string; patch_count: number }
export interface Source { source_id: string; name: string; kind: 'filesystem' | 'patchvis'; connected: boolean; root_alias?: string; provider_service_id?: string }
export interface SlideRef { source_id: string; slide_id: string; content_version: string }
export interface AssetRef { source_id: string; asset_id: string; content_version: string }
export interface Geometry { x: number; y: number; width: number; height: number }
export interface NativeLevel { level: number; scale_x: number; scale_y: number; dimensions_px: [number, number] }
export interface Resource {
  kind: 'slide' | 'asset'; source_id: string; slide_id?: string; asset_id?: string;
  content_version: string; relative_locator: string; version_strength: string; display_name?: string;
  metadata: Record<string, unknown> & { dimensions_l0?: [number, number]; pixel_size_px?: [number, number]; objective_power?: number | null; mpp_x?: number | null; mpp_y?: number | null; native_levels?: NativeLevel[] };
}
export type PixelSource = { type: 'asset'; asset_ref: AssetRef } | { type: 'slide_region'; slide_ref: SlideRef; geometry_l0: Geometry };
export interface PhysicalScale {
  source: 'pathodynamics-h5'; reference_mpp: number; native_mpp: [number, number]; effective_mpp: [number, number]; field_um: [number, number]; small_upsampling: boolean;
  objective_power?: number; objective_power_source?: 'workspace' | 'slide_metadata'; effective_magnification?: [number, number];
}
export interface PixelVersion { patch_id: string; pixel_version: number; pixel_size_px: [number, number]; source: PixelSource; recipe: Record<string, unknown>; magnification?: { target: number; scan: number; effective: [number, number]; scan_source: 'workspace' | 'slide_metadata' }; physical_scale?: PhysicalScale }
export interface BindingPointer { binding_id: string; revision: number }
export interface Binding extends BindingPointer { pixel_version: number; slide_ref: SlideRef; geometry_l0: Geometry; patch_to_slide_l0: number[][]; state: string; origin?: string }
export interface Patch {
  patch_id: string; collection_id: string; external_patch_id: string; current_pixel_version: number;
  current_binding: BindingPointer | null; input_provenance: Record<string, unknown>; metadata: Record<string, unknown>;
  pixel: PixelVersion; location: Binding | null; location_status: string; location_issues: unknown[]; context_eligible: boolean;
}
export interface Context { slide_ref: SlideRef; geometry_l0: Geometry; patch_to_slide_l0: number[][]; dimensions_l0: [number, number]; thumbnail_url: string; region_url: string }
export interface Page<T> { items: T[]; total: number; offset: number; limit: number }
export interface JobRow { external_patch_id: string; status: string; issues: unknown[] }
export interface Job {
  job_id: string; kind?: string; state: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted';
  checkpoint: number; total: number; cancel_requested: boolean;
  result: { succeeded: number; skipped: number; conflict: number; failed: number }; rows?: JobRow[];
  error?: unknown;
}
export interface SlideViewport { x: number; y: number; width: number; height: number }
export interface SlideView { slide_ref: SlideRef; viewport?: SlideViewport; objective_power_override?: number | null; paused?: boolean }
export interface ViewState {
  viewer_mode?: 'patch' | 'slide'; selected_collection_id?: string | null; selected_patch_id?: string | null;
  comparison_ids?: string[]; slide_view?: SlideView | null; search?: string; offset?: number;
}
export interface ErrorBody { code: string; message: string; retryable?: boolean; resource_ref?: unknown }
export interface ServerProfile { server_id: string; name: string; kind: 'local' | 'remote'; endpoint?: string; service_id?: string }
export interface ServiceInfo { status: string; service_id: string; name: string; capabilities: { direct_open?: boolean; native_picker?: boolean; directory_browser: boolean; directory_workspaces: boolean; slide_extensions: string[]; patch_workspaces?: boolean; pathodynamics_h5?: boolean; coordinate_collections?: boolean; coordinate_collection_delete?: boolean; native_coordinate_split?: boolean } }
export interface DirectoryEntry { name: string; path: string }
export interface DirectoryListing { path: string | null; parent: string | null; roots: DirectoryEntry[]; directories: DirectoryEntry[] }
export interface PatchInputJob { job_id: string; collection_id: string; name: string; kind: 'coordinates' | 'images'; total: number; magnification?: number; slide_name?: string; reference_mpp?: number; source_format?: 'pathodynamics-h5'; part?: number; parts?: number }
export interface InputListing extends DirectoryListing { files: (DirectoryEntry & { kind: 'slide' | 'h5' })[] }
export interface OpenResult { workspace: Workspace; wsi: string | null; h5: string[] }
export type OpenKind = 'files' | 'directory';
export interface DirectoryScan {
  job_id: string | null; state: 'idle' | 'queued' | 'running' | 'completed' | 'failed' | 'interrupted';
  processed: number; registered: number; failed: number; total: number | null;
  errors: { relative_locator: string; code: string; message: string }[]; current_file?: string | null;
  input_format?: 'patchvis-workspace/1.0'; coordinate_sets?: number; image_sets?: number; patch_jobs?: PatchInputJob[];
}
export interface DirectoryWorkspace { workspace: Workspace; source: Source; discovery: DirectoryScan }
