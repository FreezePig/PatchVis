"""Worker checkpoint and explicit recovery contracts using bounded batch barriers."""
from dataclasses import dataclass, field
from threading import Event, get_ident

import pytest

from conftest import API, error, ok, ref, wait_job, Workspace


@dataclass
class BatchGate:
    """Pause exactly one committed boundary without an unbounded teardown wait."""
    end: int = 2
    failure: str | None = None
    entered: Event = field(default_factory=Event)
    release: Event = field(default_factory=Event)
    thread_id: int | None = None

    def __call__(self, job_id, end):
        if end != self.end:
            return
        self.thread_id = get_ident()
        self.entered.set()
        if not self.release.wait(5):
            raise RuntimeError("Contract test did not release its batch gate within five seconds")
        if self.failure:
            raise RuntimeError(self.failure)

    def wait(self):
        assert self.entered.wait(5), "Worker did not reach the requested batch boundary within five seconds"


def coordinate_manifest(local, *, count=5, import_id="recoverable-coordinates"):
    return local.ws.manifest("coordinates", [local.coordinate_row(f"coordinate-{index:03d}")
        for index in range(count)], import_id=import_id)


def assert_complete_coordinate_groups(ws, count):
    snapshot = ws.export()
    assert len(snapshot["patches"]) == len(snapshot["pixel_versions"]) == len(snapshot["binding_revisions"]) == count
    patch_ids = {patch["patch_id"] for patch in snapshot["patches"]}
    assert len(patch_ids) == count
    assert {pixel["patch_id"] for pixel in snapshot["pixel_versions"]} == patch_ids
    assert {binding["patch_id"] for binding in snapshot["binding_revisions"]} == patch_ids
    assert all(pixel["pixel_version"] == 1 for pixel in snapshot["pixel_versions"])
    assert all(binding["revision"] == binding["pixel_version"] == 1 for binding in snapshot["binding_revisions"])
    assert all(patch["current_pixel_version"] == 1 for patch in snapshot["patches"])
    return snapshot


@pytest.mark.parametrize("hook,visible", [("before_commit", 0), ("after_commit", 2)])
def test_batch_data_row_results_and_checkpoint_are_atomic_across_failure(local, hook, visible):
    ws, jobs = local.ws, local.api.runtime.jobs
    manifest = coordinate_manifest(local)
    gate = BatchGate(failure=f"Simulated crash at {hook}")
    setattr(jobs, hook, gate)
    try:
        submitted = ws.submit(manifest)
        jid = submitted["job_id"]
        gate.wait()
        assert gate.thread_id != get_ident()
        observed = ok(ws.client.get(f"{API}/jobs/{jid}"))
        assert observed["state"] == "running"
        assert observed["checkpoint"] == visible
        assert observed["total"] == 5
        assert len(observed["rows"]) == visible
        assert observed["result"] == {"succeeded": visible, "skipped": 0, "conflict": 0, "failed": 0}
        assert ws.query()["total"] == visible
        before = assert_complete_coordinate_groups(ws, visible)
        assert len(before["original_inputs"]) == 1
        if hook == "after_commit":
            # A committed batch does not permit a second worker to start this job.
            error(ws.client.post(f"{API}/jobs/{jid}/resume", json={"mode": "continue"}), 409, "job_conflict")
            assert ws.submit(manifest)["job_id"] == jid
    finally:
        gate.release.set()
    failed = wait_job(ws.client, jid, states={"failed"})
    setattr(jobs, hook, None)
    assert failed["checkpoint"] == visible
    assert failed["rows"] == observed["rows"]
    assert failed["result"] == observed["result"]
    assert gate.failure in failed["error"]
    assert assert_complete_coordinate_groups(ws, visible)["patches"] == before["patches"]
    # Re-submission is idempotent even after a worker failure; recovery is explicit.
    same = ws.submit(manifest)
    assert same["job_id"] == jid and same["state"] == "failed"
    resumed = ok(ws.client.post(f"{API}/jobs/{jid}/resume", json={"mode": "continue"}))
    assert resumed["job_id"] == jid
    completed = wait_job(ws.client, jid, states={"succeeded"})
    assert completed["checkpoint"] == completed["total"] == 5
    assert completed["result"] == {"succeeded": 5, "skipped": 0, "conflict": 0, "failed": 0}
    assert len(completed["rows"]) == 5
    assert {row["external_patch_id"] for row in completed["rows"]} == {
        row["external_patch_id"] for row in manifest["items"]}
    final = assert_complete_coordinate_groups(ws, 5)
    prior_ids = {patch["patch_id"] for patch in before["patches"]}
    assert prior_ids <= {patch["patch_id"] for patch in final["patches"]}
    assert len(final["original_inputs"]) == len(ws.json("GET", "/jobs")["items"]) == 1


def test_cooperative_cancel_keeps_only_complete_batches_and_continue_is_unique(local):
    ws, jobs = local.ws, local.api.runtime.jobs
    manifest = coordinate_manifest(local)
    gate = BatchGate()
    jobs.after_commit = gate
    try:
        jid = ws.submit(manifest)["job_id"]
        gate.wait()
        committed = ok(ws.client.get(f"{API}/jobs/{jid}"))
        assert committed["checkpoint"] == 2
        assert committed["state"] == "running"
        before = assert_complete_coordinate_groups(ws, 2)
        cancelled = ok(ws.client.post(f"{API}/jobs/{jid}/cancel"))
        assert cancelled["cancel_requested"] is True
        assert cancelled["checkpoint"] == 2
    finally:
        gate.release.set()
    terminal = wait_job(ws.client, jid, states={"cancelled"})
    jobs.after_commit = None
    assert terminal["checkpoint"] == 2
    assert terminal["total"] == 5
    assert terminal["cancel_requested"] is True
    assert terminal["result"] == {"succeeded": 2, "skipped": 0, "conflict": 0, "failed": 0}
    assert len(terminal["rows"]) == 2
    assert assert_complete_coordinate_groups(ws, 2)["patches"] == before["patches"]
    same = ws.submit(manifest)
    assert same["job_id"] == jid and same["state"] == "cancelled"
    resumed = ok(ws.client.post(f"{API}/jobs/{jid}/resume", json={"mode": "continue"}))
    assert resumed["job_id"] == jid
    completed = wait_job(ws.client, jid, states={"succeeded"})
    assert completed["cancel_requested"] is False
    assert completed["checkpoint"] == 5
    assert completed["result"] == {"succeeded": 5, "skipped": 0, "conflict": 0, "failed": 0}
    final = assert_complete_coordinate_groups(ws, 5)
    assert {patch["patch_id"] for patch in before["patches"]} <= {patch["patch_id"] for patch in final["patches"]}
    error(ws.client.post(f"{API}/jobs/{jid}/resume", json={"mode": "continue"}), 409, "job_conflict")


def test_cancelling_a_queued_job_never_imports_its_rows(local):
    ws, jobs = local.ws, local.api.runtime.jobs
    gate = BatchGate()
    jobs.after_commit = gate
    try:
        first = ws.submit(coordinate_manifest(local, count=3, import_id="occupy-worker"))
        gate.wait()
        pending_manifest = ws.manifest("coordinates", [local.coordinate_row("never-committed")],
                                       import_id="cancel-while-queued", collection_id="cancelled-collection")
        pending = ws.submit(pending_manifest)
        assert pending["state"] == "queued"
        cancelled = ok(ws.client.post(f"{API}/jobs/{pending['job_id']}/cancel"))
        assert cancelled["state"] == "cancelled"
        assert cancelled["checkpoint"] == 0
        assert cancelled["rows"] == []
    finally:
        gate.release.set()
    wait_job(ws.client, first["job_id"], states={"succeeded"})
    jobs.after_commit = None
    after = ok(ws.client.get(f"{API}/jobs/{pending['job_id']}"))
    assert after["state"] == "cancelled" and after["checkpoint"] == 0
    assert after["result"] == {"succeeded": 0, "skipped": 0, "conflict": 0, "failed": 0}
    assert ws.query(collection_id="cancelled-collection")["total"] == 0
    assert_complete_coordinate_groups(ws, 3)


def test_retry_errors_is_explicit_and_skips_successful_unique_rows(local):
    ws = local.ws
    path = local.files.root / "asset-b.png"
    held = path.with_suffix(".held")
    path.replace(held)  # Retain the exact original version for a later reconnect.
    manifest = ws.manifest("images", [local.image_row("a-success"), {
        "external_patch_id": "b-temporarily-missing", "asset_ref": ref(local.asset_b)}], import_id="retry-row-errors")
    try:
        first = wait_job(ws.client, ws.submit(manifest)["job_id"], states={"succeeded"})
        assert first["checkpoint"] == 2
        assert first["result"] == {"succeeded": 1, "skipped": 0, "conflict": 0, "failed": 1}
        assert {row["status"] for row in first["rows"]} == {"succeeded", "failed"}
        original_patch = ws.query()["items"][0]
        original_pixels = ws.export()["pixel_versions"]
    finally:
        held.replace(path)
    repeated = ws.submit(manifest)
    assert repeated["job_id"] == first["job_id"]
    assert repeated["state"] == "succeeded" and repeated["result"] == first["result"]
    assert ws.query()["total"] == 1  # Restoring a resource alone never reruns an import.
    error(ws.client.post(f"{API}/jobs/{first['job_id']}/resume", json={"mode": "continue"}), 409, "job_conflict")
    resumed = ok(ws.client.post(f"{API}/jobs/{first['job_id']}/resume", json={"mode": "retry_errors"}))
    assert resumed["job_id"] == first["job_id"]
    final = wait_job(ws.client, first["job_id"], states={"succeeded"})
    assert final["checkpoint"] == final["total"] == 2
    assert final["result"] == {"succeeded": 1, "skipped": 1, "conflict": 0, "failed": 0}
    assert {row["external_patch_id"]: row["status"] for row in final["rows"]} == {
        "a-success": "skipped", "b-temporarily-missing": "succeeded"}
    assert ws.query()["total"] == 2
    assert ws.patch(original_patch["patch_id"]) == original_patch
    snapshot = ws.export()
    assert len(snapshot["pixel_versions"]) == 2
    assert all(pixel["pixel_version"] == 1 for pixel in snapshot["pixel_versions"])
    assert original_pixels[0] in snapshot["pixel_versions"]
    assert snapshot["binding_revisions"] == []
    assert len(ws.json("GET", "/jobs")["items"]) == 1


def test_committed_failed_job_reopens_without_implicit_restart(api_factory, input_images):
    with api_factory() as first:
        ws = first.workspace("Recover after service restart")
        source = ws.source(input_images.root)
        slide = ws.register(source["source_id"], "slide", "small-slide.png")
        manifest = ws.manifest("coordinates", [{"external_patch_id": f"persisted-{index}",
            "slide_ref": ref(slide), "geometry_l0": {"x": 20, "y": 12, "width": 40, "height": 32},
            "sampling": {"output_size_px": [40, 32]}} for index in range(5)], import_id="persisted-failure")
        gate = BatchGate(failure="Simulated worker exit after durable batch")
        first.runtime.jobs.after_commit = gate
        try:
            jid = ws.submit(manifest)["job_id"]
            gate.wait()
        finally:
            gate.release.set()
        failed = wait_job(ws.client, jid, states={"failed"})
        assert failed["checkpoint"] == 2
        committed = assert_complete_coordinate_groups(ws, 2)
        wid = ws.wid
    with api_factory() as reopened:
        ws = Workspace(reopened.client, wid)
        persisted = ok(reopened.client.get(f"{API}/jobs/{jid}"))
        assert persisted["state"] == "failed"
        assert persisted["checkpoint"] == 2
        assert persisted["result"] == failed["result"]
        assert assert_complete_coordinate_groups(ws, 2)["patches"] == committed["patches"]
        assert ws.submit(manifest)["job_id"] == jid
        ok(reopened.client.post(f"{API}/jobs/{jid}/resume", json={"mode": "continue"}))
        completed = wait_job(reopened.client, jid, states={"succeeded"})
        assert completed["checkpoint"] == 5
        assert completed["result"] == {"succeeded": 5, "skipped": 0, "conflict": 0, "failed": 0}
        assert len(ws.json("GET", "/jobs")["items"]) == 1
        final = assert_complete_coordinate_groups(ws, 5)
        assert {patch["patch_id"] for patch in committed["patches"]} <= {
            patch["patch_id"] for patch in final["patches"]}
