from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
from select import select
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from IntegrationAndEvaluation.code import check_delivery, run_task, task_batch
from IntegrationAndEvaluation.code.tests.test_task_batch import MAKE_DISPATCH, constrain_ct


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def digest(raw):
    return sha256(raw).hexdigest()


def materials_identity(path):
    raw = path.read_bytes()
    return raw, {"manifest_sha256": digest(raw), "manifest_and_source_digest": digest(b"sources:" + raw)}


class WorkbenchHTTP:
    def __init__(self):
        self.task_path = "/api/tasks/task"
        self.run_path = self.task_path + "/runs/model"
        self.handoff_path = self.task_path + "/handoffs/model"
        self.capability_path = self.run_path + "/capability-reports"
        self.batch_path = self.run_path + "/t5-batch"
        self.binding = {"task_id": "task", "run_id": "model", "config_id": "config", "config_revision": 3,
                        "config_digest": "config-sha", "evidence_version": "evidence-sha", "model_version": "model-sha",
                        "rules_version": "rules-sha"}
        self.snapshot = {key: self.binding[key] for key in ("task_id", "config_id", "config_revision", "config_digest")}
        self.snapshot.update(mode="real", confirmation_event_refs=["confirmed"], confirmed_values={"candidateLimit": 4})
        self.confirmation = {"id": "confirmed", "mode": "real", "type": "confirmed"}
        self.task = {"task": {"id": "task", "config_id": "config", "mode": "real", "revision": 3},
                     "revision": 3, "snapshot": self.snapshot, "confirmation": self.confirmation, "feedback": []}
        self.run = {"task_id": "task", "id": "model", "config_revision": 3, "binding": self.binding,
                    "status": "completed", "purpose": "modeling", "snapshot": self.snapshot, "result": {"modelValid": True},
                    "generation_ready": False, "capability_status": "pending", "capability_reports": [],
                    "current_capability_report_sha256": None}
        self.registration = None
        self.archives = {}
        self.requests = []
        self.batch_posts = []
        self.drop_feedback_reply = False
        self.revised_run = None

    def source(self, purpose):
        return encoded({"purpose": purpose, "binding": self.binding, "bundle_digest": "source-bundle",
                        "confirmation": self.confirmation, "generation_ready": False})

    def dispatch(self):
        record = self.run["capability_reports"][0]
        return encoded({"purpose": "dispatch", "binding": self.binding, "bundle_digest": digest(encoded(record)),
                        "evidence": record})

    def read_dispatch(self, path, binding):
        dispatch = json.loads(path.read_bytes())
        assert binding == dispatch["binding"]
        return {"binding": {**binding, "bundle_digest": dispatch["bundle_digest"]},
                "dispatchScope": dispatch["evidence"]["scope"], "capabilityEvidence": dispatch["evidence"]}

    def resolve(self, method, url, raw):
        self.requests.append((method, url, raw))
        parsed = urlsplit(url)
        path, query = parsed.path, parse_qs(parsed.query)
        if method == "GET":
            if path == self.task_path:
                return 200, encoded(self.task)
            if path == self.run_path:
                return 200, encoded(self.run)
            if self.revised_run and path == self.run_path + "-revised":
                return 200, encoded(self.revised_run)
            if self.revised_run and path == self.handoff_path + "-revised" and query == {"purpose": ["review"]}:
                return 200, encoded({"purpose": "review", "binding": self.revised_run["binding"],
                                     "bundle_digest": "revised-bundle", "confirmation": self.task["confirmation"]})
            if path == self.batch_path:
                return 200, encoded({"batch": self.registration})
            if path == self.handoff_path:
                purpose, = query["purpose"]
                if purpose != "dispatch":
                    return 200, self.source(purpose)
                if not self.run["generation_ready"]:
                    return 422, encoded({"code": "generation_not_ready", "message": "coverage is unavailable"})
                return 200, self.dispatch()
            if path.startswith(self.capability_path + "/"):
                archive, *source = path.removeprefix(self.capability_path + "/").split("/")
                return 200, self.archives[archive][bool(source)]
        if path == self.capability_path and method == "POST":
            assert query == {"revision": [str(self.run["config_revision"])]}
            report = json.loads(raw)
            previous = self.run["capability_reports"]
            if digest(raw) not in self.archives:
                settings = report["settings"]
                purpose = report["t2_handoff"]["purpose"]
                disposition = "engineering_only" if purpose == "preflight" else ("unsupported" if settings["budget"] == 1 else "pass")
                source = self.source(purpose)
                receipt = {"sha256": digest(raw), "source_sha256": digest(source), "source_purpose": purpose,
                           "disposition": disposition, "coverage": {"missing": [] if disposition == "pass" else ["slice"]},
                           "engineering_only": purpose == "preflight", "outcomes": report["outcomes"],
                           "scope": {"method": settings["method"], "materials": report["materials"], "settings": settings}}
                self.archives[digest(raw)] = (raw, source)
                previous.insert(0, receipt)
                self.run.update(generation_ready=disposition == "pass", capability_status=disposition,
                                current_capability_report_sha256=digest(raw))
            receipt = next(item for item in previous if item["sha256"] == digest(raw))
            return 200, encoded({"report": receipt, "run": self.run})
        if path == self.batch_path and method == "POST":
            claim = json.loads(raw)
            assert self.registration is None
            assert claim["dispatchDigest"] == json.loads(self.dispatch())["bundle_digest"]
            self.registration = {key: claim[name] for key, name in {"batch_id": "batchId", "operation_id": "operationId",
                                 "output_ref": "outputRef", "dispatch_digest": "dispatchDigest", "inputs_digest": "inputsDigest"}.items()}
            self.registration["binding"] = self.binding
            return 200, encoded({"batch": self.registration})
        if path == self.task_path + "/feedback/batch" and method == "POST":
            submission = json.loads(raw)
            assert submission["revision"] == self.task["revision"]
            self.batch_posts.append(submission)
            for index, item in enumerate(submission["reports"]):
                self.task["feedback"].append({"id": f"record-{index}", "task_id": "task", "report_ref": item["reportRef"],
                    "candidate_ref": item["candidateRef"], "tendency_id": item["tendencyId"], "original_text": item["originalText"],
                    "difference": item["difference"], "generation_binding": self.binding, "reviewed_binding": self.binding,
                    "intake_status": "hold_requested", "draft_revision": self.task["revision"] + 1})
            self.task["revision"] += 1
            self.task["task"]["revision"] = self.task["revision"]
            self.task.update(snapshot=None, confirmation=None)
            if self.drop_feedback_reply:
                return None, None
            return 200, encoded({"reports": self.task["feedback"]})
        if self.revised_run and method == "POST" and "/rechecks" in path:
            binding = self.revised_run["binding"]
            record_id = path.split("/")[5]
            feedback = next(item for item in self.task["feedback"] if item["id"] == record_id)
            body = json.loads(raw)
            if path.endswith("/rechecks"):
                assert body == {"runId": binding["run_id"]}
                return 200, encoded({"id": "recheck", "recheck_binding": binding, "candidate_ref": feedback["candidate_ref"]})
            return 200, encoded({"id": f"recheck-{record_id}", "binding": binding, "report_ref": body["reportRef"],
                                 "outcome": body["outcome"]})
        return 404, encoded({"code": "not_found", "message": url})


class RunTaskTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.root = Path(temp)
        self.out = self.root / "operation"
        self.materials = self.root / "materials.json"
        self.materials.write_bytes(b"actual material manifest\n")
        self.workbench = WorkbenchHTTP()
        workbench = self.workbench

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, raw = workbench.resolve(self.command, self.path, self.rfile.read(int(self.headers.get("content-length", "0"))))
                if status is not None:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            do_POST = do_GET

            def log_message(self, *args):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        self.t2_url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.probes = self.enterContext(patch.object(run_task, "probe", side_effect=self.probe))
        self.runner = self.enterContext(patch.object(task_batch, "run_batch", side_effect=self.batch))
        self.enterContext(patch.object(run_task, "materials_identity", side_effect=materials_identity))
        self.enterContext(patch.object(run_task.TaskRun, "read_dispatch", side_effect=self.workbench.read_dispatch))
        self.mode = "delivered"

    def invoke(self, *options, out=None, expected=0):
        target = out or self.out
        arguments = ["--t2-url", self.t2_url, "--task-id", "task", "--run-id", "model", "--materials", str(self.materials),
                     "--out", str(target), *options]
        with redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
            code = run_task.main(arguments)
        self.assertEqual(code, expected, stderr.getvalue())
        self.assertEqual(stdout.getvalue().strip(), str(target / "run-report.json"))
        return json.loads((target / "run-report.json").read_bytes())

    def probe(self, review, purpose, materials, out, binding, settings):
        self.assertEqual(review.read_bytes(), self.workbench.source(purpose))
        self.assertEqual(binding, self.workbench.binding)
        probe = {"binding": {**binding, "bundle_digest": "source-bundle"},
                 "t2_handoff": {"purpose": purpose, "sha256": digest(review.read_bytes())}, "materials": materials_identity(materials)[1],
                 "settings": {"method": settings["method"], "seed": settings["seed"], "budget": settings["budget"],
                              "population_size": settings["population"], "top_k": 1,
                              **{name: settings[key] for key, name in run_task.GEOMETRY_ARGS.items() if settings[key] is not None}},
                 "outcomes": {"found": settings["budget"] != 1}}
        raw = encoded(probe)
        out.mkdir(parents=True)
        path = out / f"capability-{digest(raw)}.json"
        path.write_bytes(raw)
        return path

    def batch(self, *, dispatch, out, batch_id, recheck, **options):
        recheck()
        self.assertIsNotNone(self.workbench.registration)
        if self.mode == "revoked":
            self.workbench.run.update(generation_ready=False, capability_status="unsupported")
            recheck()
        view = self.workbench.read_dispatch(dispatch, self.workbench.binding)
        binding = view["binding"]
        out.mkdir(exist_ok=True)
        (out / "t3").mkdir(exist_ok=True)
        (out / "t3" / "ledger.sqlite").touch()
        archive = out / "actual.zip"
        archive.write_bytes(b"batch-runner-verified-artifact")
        check = {"binding": binding, "batch_id": batch_id, "engineering_only": False, "selected_count": 1,
                 "archive_sha256": digest(archive.read_bytes())}
        (out / "proof.json").write_bytes(encoded(check))
        result = {"status": self.mode, "batch_id": batch_id, "binding": binding, "rounds": 1, "qualified_pairs": 1,
                  "delivery_zip": archive.name, "evidence_zip": archive.name, "delivery_check": "proof.json",
                  "counts": {"selected_count": 1}, "stop_reason": "target_reached" if self.mode == "delivered" else "rule_review_required",
                  "feedback": [], "delivery_status": "complete" if self.mode == "delivered" else "partial"}
        if self.mode == "rule_gap":
            manifest = out / "original-manifest.json"
            manifest.write_bytes(encoded({"binding": binding}))
            t4_report = out / "original-screening.json"
            t4_report.write_bytes(encoded({"binding": binding}))
            result.update(t4_report=t4_report.name, round_evidence=[{"round_number": 1, "t3_manifest": manifest.name,
                          "t3_manifest_sha256": digest(manifest.read_bytes()), "t4_report": t4_report.name}])
            for index in range(2):
                ref = f"t4-feedback-{index}"
                result["feedback"].append({"task_id": binding["task_id"], "generation_binding": binding, "review_binding": binding,
                    "report_ref": ref, "screening_report": t4_report.name,
                    "t2_request": {"revision": binding["config_revision"], "generationRunId": binding["run_id"],
                    "reviewedRunId": binding["run_id"], "rulesVersion": binding["rules_version"], "reportRef": ref,
                    "candidateRef": f"candidate-{index}", "tendencyId": "source-tendency", "originalText": "核验原句", "difference": "规则缺失"}})
        if self.mode == "unsupported":
            result.update(status="rule_gap", stop_reason="unsupported_reading_output", summary={"shortfall_reasons": ["unsupported"]},
                          delivery_zip=None, evidence_zip=None, qualified_pairs=0, rounds=0)
        (out / "batch-result.json").write_bytes(encoded(result))
        return result

    def test_exact_bytes_and_retry_before_and_after_registration(self):
        partial = self.invoke("--budget", "1", expected=1)
        self.assertEqual(partial["status"], "capability_incomplete")
        self.assertEqual(partial["capability"]["coverage"]["missing"], ["slice"])
        self.assertEqual(self.invoke("--budget", "1", expected=1)["status"], "capability_incomplete")
        self.assertEqual(self.probes.call_count, 1)
        self.assertIsNone(self.workbench.registration)
        full = self.invoke("--first-count", "1", "--controls", "3")
        for key, expected in (("t2_source", self.workbench.source("review")), ("dispatch", self.workbench.dispatch())):
            self.assertEqual((self.out / full[key]["path"]).read_bytes(), expected)
        submitted = [raw for method, url, raw in self.workbench.requests if method == "POST" and "capability-reports" in url]
        self.assertEqual(len(submitted), 2)
        self.assertEqual(submitted[-1], (self.out / full["capability"]["report"]["path"]).read_bytes())
        retry = self.invoke("--first-count", "1", "--controls", "3")
        self.assertEqual(retry["metrics"], full["metrics"])
        self.assertEqual(retry["metrics"]["unique_qualified_pairs"], 1)
        self.assertEqual(retry["metrics"]["scope"], "accepted_confirmed_t2_run_to_verified_delivery")
        wrong_settings = self.invoke("--first-count", "2", "--controls", "3", expected=1)
        self.assertEqual(wrong_settings["status"], "batch_inputs_changed")
        conflict = self.invoke("--batch-id", "another", out=self.root / "another", expected=1)
        self.assertEqual(conflict["reason"]["output_ref"], str(self.out))
        self.assertEqual(conflict["status"], "batch_already_bound")
        self.assertEqual(self.runner.call_count, 2)

    def test_preflight_reports_are_archived_without_a_batch_or_dispatch(self):
        self.workbench.snapshot["mode"] = "fixture"
        self.workbench.confirmation.update(mode="fixture", type="fixture_preflight_confirmed")
        self.workbench.task["task"]["mode"] = "fixture"
        self.workbench.run["purpose"] = "preflight"
        report = self.invoke(expected=1)
        self.assertEqual(report["status"], "engineering_only")
        self.assertEqual(report["t2_source"]["purpose"], "preflight")
        self.assertEqual(report["capability"]["disposition"], "engineering_only")
        self.assertIsNone(self.workbench.registration)
        self.runner.assert_not_called()

    def test_stale_or_unconfirmed_run_never_submits_or_spends(self):
        original = deepcopy(self.workbench.task)
        self.workbench.task.update(snapshot=None, confirmation=None)
        self.assertEqual(self.invoke(expected=1)["status"], "waiting_confirmation")
        self.workbench.task = original
        self.workbench.task["revision"] += 1
        self.workbench.task["task"]["revision"] += 1
        self.assertEqual(self.invoke(expected=1)["status"], "stale_revision")
        self.assertFalse(any(method == "POST" for method, _, _ in self.workbench.requests))
        self.runner.assert_not_called()

    def test_dispatch_revoked_during_work_and_stays_revoked_on_retry(self):
        self.mode = "revoked"
        report = self.invoke(expected=1)
        self.assertEqual(report["status"], "dispatch_revoked")
        self.assertIsNone(report["delivery_zip"])
        reopened = self.invoke(expected=1)
        self.assertEqual(reopened["status"], "dispatch_revoked")
        self.assertEqual(report["dispatch"], reopened["dispatch"])
        self.assertEqual(self.probes.call_count, 1)
        self.assertEqual(self.runner.call_count, 1)

    def test_a_missing_ledger_cannot_restart_a_previously_started_batch(self):
        self.invoke()
        (self.out / "batch" / "t3" / "ledger.sqlite").unlink()
        for _ in range(2):
            self.assertEqual(self.invoke(expected=1)["status"], "batch_evidence_missing")
        self.assertEqual(self.runner.call_count, 1)

    def test_atomic_rule_feedback_recovers_when_the_http_reply_is_lost(self):
        self.mode = "rule_gap"
        self.workbench.drop_feedback_reply = True
        failed = self.invoke(expected=2)
        self.assertEqual(failed["reason"]["code"], "t2_transport_error")
        self.assertEqual(len(self.workbench.batch_posts), 1)
        self.assertEqual(len(self.workbench.batch_posts[0]["reports"]), 2)
        recovered = self.invoke(expected=1)
        self.assertEqual(recovered["status"], "waiting_confirmation")
        self.assertEqual(recovered["current_revision"], 4)
        self.assertEqual([row["status"] for row in recovered["rule_feedback"]], ["accepted", "accepted"])
        self.assertEqual(recovered["qualified_pairs"], 1)
        self.assertIsNone(recovered["delivery_zip"])
        self.assertTrue((self.out / recovered["partial_delivery_zip"]).is_file())
        self.assertEqual(self.runner.call_count, 1)
        self.assertEqual(len(self.workbench.batch_posts), 1)

    def test_unsupported_caption_format_carries_no_rule_feedback(self):
        self.mode = "unsupported"
        report = self.invoke(expected=1)
        self.assertEqual(report["status"], "unsupported_reading_output")
        self.assertNotIn("rule_feedback", report)
        self.assertFalse(self.workbench.batch_posts)

    def test_explicit_recheck_binds_original_candidates_without_opening_a_new_batch(self):
        self.mode = "rule_gap"
        held = self.invoke(expected=1)
        task = self.workbench.task
        task["task"]["revision"] = task["revision"] = 5
        run = deepcopy(self.workbench.run)
        run["id"] = "model-revised"
        run["config_revision"] = 5
        run["snapshot"].update(config_revision=5, config_digest="new-config", confirmation_event_refs=["new-confirmation"])
        run["binding"].update(run_id=run["id"], config_revision=5, config_digest="new-config", rules_version="revised-rules")
        task.update(confirmation={"id": "new-confirmation", "type": "confirmed", "mode": "real"}, snapshot=run["snapshot"])
        self.workbench.revised_run = run
        new_binding = {**run["binding"], "bundle_digest": "revised-bundle"}

        def screen(_root, module, action, manifest_flag, manifest, old_flag, old_report, source_flag, source, out_flag, out):
            self.assertEqual((module, action), ("dataset_curation", "screen"))
            self.assertEqual(old_report, self.out / held["t4_report"])
            self.assertEqual(json.loads(source.read_bytes())["binding"], run["binding"])
            rows = [{"feedback_id": row["id"], "feedback_ref": row["report_ref"], "candidate_id": row["candidate_ref"],
                     "generation_binding": json.loads(manifest.read_bytes())["binding"], "review_binding": new_binding,
                     "screening_status": "pending_review", "t2_report": {"reportRef": f"recheck:{row['id']}",
                                                                        "outcome": "needs_review", "notes": "awaits review"}}
                    for row in task["feedback"]]
            out.write_bytes(encoded({"binding": rows[0]["generation_binding"], "review_binding": new_binding,
                                     "manifest_sha256": digest(manifest.read_bytes()), "rechecks": rows}))

        with patch("IntegrationAndEvaluation.code.check_delivery.upstream", side_effect=screen) as upstream:
            revised = self.invoke("--review-run-id", run["id"])
        upstream.assert_called_once()
        self.assertEqual(revised["status"], "rule_recheck_completed")
        self.assertEqual(revised["recheck_source"]["binding"], new_binding)
        self.assertEqual([row["receipt"]["outcome"] for row in revised["rechecks"]], ["needs_review", "needs_review"])
        self.runner.assert_called_once()
        batch_claims = [url for method, url, _ in self.workbench.requests if method == "POST" and url.endswith("/t5-batch")]
        self.assertEqual(batch_claims, [self.workbench.batch_path])


class RunTaskLiveTest(unittest.TestCase):
    """Exercise the actual T2 HTTP store and T3/T4 modules with a public CT fixture."""

    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        constrain_ct(cls.root / "constrained")
        cls.environ = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        log_path = cls.root / "workbench-stderr.txt"
        with log_path.open("w", encoding="utf-8") as log:
            cls.workbench = subprocess.Popen(["node", "--input-type=module", "--eval", MAKE_DISPATCH,
                str(cls.root), sys.executable, "numeric", "rule-gap"], cwd=check_delivery.REPO,
                env=cls.environ, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8")
        cls.addClassCleanup(cls.stop_workbench)
        if not select([cls.workbench.stdout], [], [], 60)[0]:
            raise RuntimeError(f"T2 fixture did not start: {log_path.read_text()}")
        line = cls.workbench.stdout.readline()
        if not line:
            raise RuntimeError(f"T2 fixture failed: {log_path.read_text()}")
        service = json.loads(line)
        cls.origin, cls.tasks = service["origin"], service["outputs"]

    @classmethod
    def stop_workbench(cls):
        cls.workbench.stdin.close()
        try:
            cls.workbench.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.workbench.kill()
            cls.workbench.wait()
        cls.workbench.stdout.close()

    def task(self, name):
        item = self.tasks[name]
        return run_task.T2Client(self.origin, item["taskId"], item["runId"])

    def invoke(self, name, *options, expected=0, out=None, run_id=None):
        item = self.tasks[name]
        target = out or self.root / name / "t5"
        cli = Path(run_task.__file__).resolve()
        geometry = ("--controls", "3", "--margin-px", "2") if name == "numeric" else ()
        result = subprocess.run([sys.executable, "-B", str(cli), "--t2-url", self.origin, "--task-id", item["taskId"],
                                 "--run-id", run_id or item["runId"], "--materials", item["materials"], "--out", str(target),
                                 "--first-count", "1", *geometry, *options],
                                cwd=check_delivery.REPO, env=self.environ, capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(result.returncode, expected, result.stderr or result.stdout)
        path = Path(result.stdout.strip())
        self.assertEqual(path, target / "run-report.json")
        return json.loads(path.read_bytes())

    def start_model(self, api, snapshot, key):
        runs = api.task_path + "/runs"
        run = api.post(runs, {"snapshot": snapshot, "purpose": "modeling", "requestKey": key})
        for _ in range(100):
            if run["status"] != "running":
                break
            sleep(0.05)
            run = api.get(f"{runs}/{run['id']}")
        self.assertEqual(run["status"], "completed")
        self.assertTrue(run["result"]["modelValid"], run["result"]["diagnostics"])
        return run

    def test_live_delivery_reuses_the_confirmed_revision_quota(self):
        name = "numeric"
        out = self.root / name / "t5"
        api = self.task(name)
        weak = self.invoke(name, "--budget", "1", expected=1)
        self.assertEqual(weak["status"], "capability_incomplete")
        self.assertIsNone(api.get(api.batch_path)["batch"])
        delivered = self.invoke(name)
        self.assertEqual((delivered["rounds"], delivered["qualified_pairs"], delivered["counts"]["remaining_candidate_limit"]), (3, 2, 3))
        self.assertEqual([row["new_pair_count"] for row in json.loads((out / delivered["batch_result"]).read_bytes())["round_evidence"]], [1, 0, 1])
        archive = out / delivered["delivery_zip"]
        self.assertEqual(check_delivery.check_delivery(archive)["selected_count"], 2)
        again = self.invoke(name)
        self.assertEqual(again["metrics"], delivered["metrics"])
        self.assertEqual(again["delivery_sha256"], delivered["delivery_sha256"])
        self.assertEqual(self.invoke(name, "--batch-id", "different", out=out.with_name("different"), expected=1)["status"], "batch_already_bound")
        duplicate = self.start_model(api, api.get(api.task_path)["snapshot"], "duplicate-confirmation-model")
        conflict = self.invoke(name, out=out.with_name("other-run"), run_id=duplicate["id"], expected=1)
        self.assertEqual(conflict["status"], "batch_already_bound")
        self.assertEqual((conflict["reason"]["output_ref"], conflict["reason"]["run_id"]), (str(out), delivered["run_id"]))

    def test_live_recheck_reuses_original_candidate_after_operator_confirmation(self):
        name = "rule-gap"
        out = self.root / name / "t5"
        api = self.task(name)
        held = self.invoke(name, expected=1)
        self.assertEqual(held["status"], "waiting_confirmation")
        feedback, = held["rule_feedback"]
        first_receipt = feedback["receipt"]
        original_screen = (out / held["t4_report"]).read_bytes()
        initial, = json.loads(original_screen)["reviews"]
        self.assertEqual(initial["status"], "rule_gap")
        self.assertEqual([row["code"] for row in initial["rule_differences"]], ["original_diameter_interval_omitted"])
        repeat, = self.invoke(name, expected=1)["rule_feedback"]
        self.assertEqual(repeat["receipt"]["id"], first_receipt["id"])
        draft = api.get(api.task_path)
        self.assertIsNone(draft["confirmation"])
        self.assertEqual(draft["revision"], held["binding"]["config_revision"] + 1)

        # The test operator supplies the missing interval and owns the new confirmation.
        requirement = {"id": "source-interval", "label": "原句的同灶长径闭区间", "kind": "measurement_range",
                       "tendencyId": first_receipt["tendency_id"], "metric": "max_axial_diameter", "lower": 79, "upper": 81, "unit": "mm"}
        edit = {"revision": draft["revision"], "config": {"requirements": [*draft["config"]["requirements"], requirement],
                "feedbackResolutions": [{"feedbackId": first_receipt["id"], "text": "补录原句的同灶最大轴位长径 79–81 mm。"}]}}
        revised = json.loads(api.request("PUT", api.task_path, encoded(edit)))
        confirmed = api.post(f"{api.task_path}/confirm", {"revision": revised["revision"], "acknowledge": True, "actor": "T5 开发回归操作者"})
        model = self.start_model(api, confirmed["snapshot"], "revised-source-rule-model")
        result = self.invoke(name, "--review-run-id", model["id"])
        self.assertEqual((result["status"], result["qualified_pairs"], result["rounds"]), ("rule_recheck_completed", 0, 1))
        recheck, = result["rechecks"]
        screened = (out / recheck["path"]).read_bytes()
        reviewed, = json.loads(screened)["reviews"]
        self.assertEqual(reviewed["candidate_id"], initial["candidate_id"])
        self.assertEqual(reviewed["facts"]["candidate_diameter_mm"], initial["facts"]["candidate_diameter_mm"])
        self.assertEqual(reviewed["rule_differences"], [])
        self.assertEqual([row["status"] for row in reviewed["facts"]["rule_checks"]], ["pass", "pass"])
        self.assertIn("unannotated_neighboring_structures_unverified", reviewed["reasons"])
        self.assertEqual(recheck["receipt"]["outcome"], "needs_review")
        replayed, = self.invoke(name, "--review-run-id", model["id"])["rechecks"]
        self.assertEqual(replayed["receipt"]["id"], recheck["receipt"]["id"])
        self.assertEqual(replayed["sha256"], recheck["sha256"])
        self.assertEqual((out / held["t4_report"]).read_bytes(), original_screen)
        self.assertIsNone(api.get(f"{api.task_path}/runs/{model['id']}/t5-batch")["batch"])
