"""Tests for background jobs. Run from backend/:  py -m unittest test_jobs"""

import io
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("RATE_LIMITS", "")

from PIL import Image

import app as app_module
import jobs


def _png():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "PNG")
    return buf.getvalue()


class JobsTest(unittest.TestCase):
    def setUp(self):
        uploads = tempfile.TemporaryDirectory()
        self.addCleanup(uploads.cleanup)
        patch = mock.patch.object(app_module, "UPLOAD_DIR", Path(uploads.name))
        patch.start()
        self.addCleanup(patch.stop)
        self.client = app_module.app.test_client()
        self.gates = []
        self.addCleanup(lambda: [gate.set() for gate in self.gates])

    def block(self, lane):
        """Keeps every worker of a lane busy until the returned event is set."""
        gate = threading.Event()
        self.gates.append(gate)
        blockers = [jobs.submit(lambda job: gate.wait(20) and {}, lane, app_module.error_for_user) for _ in range(jobs.LANES[lane])]
        self.wait_until(lambda: all(job.status == "running" for job in blockers))
        return gate

    def wait_until(self, condition):
        deadline = time.time() + 20
        while not condition():
            self.assertLess(time.time(), deadline, "timed out")
            time.sleep(0.01)

    def post(self, url="/api/convert", files=(("file", "a.png"),), body=None, **fields):
        data = {"target_format": "jpg", "background": "1", **fields}
        for field, name in files:
            data.setdefault(field, []).append((io.BytesIO(body or _png()), name))
        return self.client.post(url, data=data, content_type="multipart/form-data")

    def status(self, response):
        return self.client.get(response.get_json()["status_url"]).get_json()

    def finish(self, response):
        self.wait_until(lambda: self.status(response)["status"] in ("done", "failed"))
        return self.status(response)

    def test_background_job_reports_its_result(self):
        response = self.post()
        self.assertEqual(response.status_code, 202)
        answer = self.finish(response)
        self.assertEqual(answer["status"], "done")
        got = self.client.get(answer["result"]["download_url"])
        self.addCleanup(got.close)
        self.assertEqual(Image.open(io.BytesIO(got.data)).format, "JPEG")

    def test_failed_job_reports_the_reason(self):
        answer = self.finish(self.post(body=b"junk"))
        self.assertEqual(answer["status"], "failed")
        self.assertIn("could not be processed", answer["error"])
        batch = self.finish(self.post("/api/convert/batch", files=[("files", "x.png")], body=b"junk"))
        self.assertEqual((batch["error"], len(batch["details"])), ("No files could be converted", 1))

    def test_wrong_requests_are_refused_at_once(self):
        self.assertEqual(self.post(target_format="docx").status_code, 400)
        self.assertEqual(self.post("/api/pdf/rotate", angle="x").status_code, 400)

    def test_waiting_jobs_know_their_place(self):
        gate = self.block("general")
        first, second = self.post(), self.post()
        ahead = self.status(first)["ahead"]
        self.assertGreaterEqual(ahead, jobs.LANES["general"])
        self.assertEqual(self.status(second), {"job_id": second.get_json()["job_id"], "status": "queued", "ahead": ahead + 1})
        gate.set()
        self.assertEqual(self.finish(second)["status"], "done")

    def test_batch_reports_progress(self):
        seen, step = [], threading.Semaphore(0)
        self.addCleanup(step.release, 5)
        original = app_module.run_builtin_conversion

        def one_step(*args):
            step.acquire(timeout=20)
            return original(*args)

        with mock.patch.object(app_module, "run_builtin_conversion", one_step):
            response = self.post("/api/convert/batch", files=[("files", "a.png"), ("files", "b.png")])
            for expected in (0, 1):
                self.wait_until(lambda: self.status(response).get("done") == expected)
                seen.append(self.status(response))
                step.release()
            self.assertEqual(self.finish(response)["result"]["converted"], 2)
        self.assertEqual([(s["status"], s["total"]) for s in seen], [("running", 2)] * 2)

    def test_office_documents_do_not_hold_up_other_conversions(self):
        self.block("office")
        self.assertEqual(self.finish(self.post())["status"], "done")

    def test_office_routes_use_their_own_lane(self):
        with mock.patch.dict(app_module.SUPPORTED_ROUTES, {("docx", "pdf"): "office_to_pdf"}):
            self.assertEqual(app_module.lane_for(["txt", "docx"], "pdf"), "office")
        self.assertEqual(app_module.lane_for(["png"], "jpg"), "general")

    def test_full_queue_refuses_new_work_and_keeps_no_uploads(self):
        self.block("general")
        with mock.patch.object(jobs, "MAX_WAITING", 0):
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(list(app_module.UPLOAD_DIR.iterdir()), [])

    def test_uploads_are_deleted_after_success_and_failure(self):
        for body in (None, b"junk"):
            self.finish(self.post(body=body))
        self.assertEqual(list(app_module.UPLOAD_DIR.iterdir()), [])

    def test_old_jobs_are_forgotten(self):
        response = self.post()
        self.finish(response)
        with mock.patch.object(jobs, "KEEP_SECONDS", -1):
            self.finish(self.post())
            self.assertEqual(self.client.get(response.get_json()["status_url"]).status_code, 404)

    def test_results_cannot_be_guessed_and_paths_cannot_escape(self):
        url = self.finish(self.post())["result"]["download_url"]
        self.assertRegex(url, r"^/api/download/[0-9a-f]{32}\.jpg$")
        outside = app_module.OUTPUT_DIR.parent / "converter_test_outside.txt"
        outside.write_text("secret")
        self.addCleanup(outside.unlink)
        for path in ("..%5C", "..%2F", "%2e%2e%5C"):
            self.assertEqual(self.client.get(f"/api/download/{path}{outside.name}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
