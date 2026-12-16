"""Run a confirmed T2 task through capability, generation and verified delivery."""

from argparse import ArgumentParser, ArgumentTypeError
from contextlib import contextmanager
from datetime import UTC, datetime
from fcntl import LOCK_EX, LOCK_NB, flock
from hashlib import file_digest as hash_file, sha256
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
import sys
from time import monotonic
from urllib.parse import quote, urlsplit


T3_ROOT = Path(__file__).resolve().parents[2] / "RegionAugmentationEngine/code"
sys.path.insert(0, str(T3_ROOT))

from region_augmentation.io import canonical_digest, load_json, write_bytes, write_json

SEARCH_ARGS = ("method", "seed", "budget", "population", "first_count")
GEOMETRY_ARGS = {"controls": "n_controls", "margin_px": "margin_px", "max_displacement_px": "max_displacement_px"}


class RunError(ValueError):
    def __init__(self, status, code, message, **details):
        super().__init__(message)
        self.status = status
        self.reason = {"code": code, "message": message, **details}


class T2HTTPError(RunError):
    def __init__(self, status, method, route, response):
        self.code = response.get("code", "t2_http_error")
        state = {
            "stale_revision": "stale_revision",
            "unconfirmed_snapshot": "waiting_confirmation",
            "run_not_completed": "run_not_completed",
            "t5_dispatch_changed": "dispatch_changed",
            "t5_batch_already_bound": "batch_already_bound",
        }.get(self.code, "failed")
        super().__init__(state, self.code, response.get("message", f"T2 returned HTTP {status}"),
                         http_status=status, method=method, route=route, details=response.get("details"))


def require(condition, code, message, *, status="failed", **details):
    if not condition:
        raise RunError(status, code, message, **details)


def json_object(raw, label):
    try:
        document = json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise RunError("failed", "invalid_json", f"{label} did not contain valid JSON") from error
    require(isinstance(document, dict), "invalid_json", f"{label} must contain a JSON object")
    return document


class T2Client:
    def __init__(self, url, task_id, run_id):
        endpoint = urlsplit(url)
        require(endpoint.scheme in ("http", "https") and endpoint.hostname and endpoint.username is None
                and endpoint.password is None and not endpoint.query and not endpoint.fragment,
                "invalid_t2_url", "T2 URL must be an HTTP(S) service URL without credentials, a query, or a fragment")
        self.url = endpoint.geturl().rstrip("/")
        self.endpoint = endpoint
        self.task_path = f"/api/tasks/{quote(task_id, safe='')}"
        self.run_path = f"{self.task_path}/runs/{quote(run_id, safe='')}"
        self.handoff_path = f"{self.task_path}/handoffs/{quote(run_id, safe='')}"
        self.capability_path = f"{self.run_path}/capability-reports"
        self.batch_path = f"{self.run_path}/t5-batch"

    def request(self, method, route, payload=None):
        connection_class = HTTPSConnection if self.endpoint.scheme == "https" else HTTPConnection
        connection = connection_class(self.endpoint.hostname, self.endpoint.port, timeout=30)
        path = self.endpoint.path.rstrip("/") + route
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        try:
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
            if not 200 <= response.status < 300:
                try:
                    diagnosis = json_object(data, "T2 error response")
                except RunError:
                    diagnosis = {}
                raise T2HTTPError(response.status, method, route, diagnosis)
            return data
        except (OSError, HTTPException) as error:
            raise RunError("failed", "t2_transport_error", str(error), method=method, route=route) from error
        finally:
            connection.close()

    def get(self, path):
        return json_object(self.request("GET", path), path)

    def post(self, path, payload):
        return json_object(self.request("POST", path, json.dumps(payload, ensure_ascii=False).encode("utf-8")), path)

    def handoff(self, purpose):
        return self.request("GET", f"{self.handoff_path}?purpose={purpose}")


@contextmanager
def locked_operation(root, identity):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".run.lock").open("ab") as lock:
        try:
            flock(lock, LOCK_EX | LOCK_NB)
        except BlockingIOError as error:
            raise RunError("failed", "output_in_use", "Another invocation is using this output directory") from error
        path = root / "run-operation.json"
        if path.exists():
            operation = load_json(path)
            require(all(operation.get(key) == value for key, value in identity.items()), "output_identity_mismatch",
                    "The output directory belongs to another T2 service, task, run, or batch")
        else:
            reserved = ("run-report.json", "run-start.json", "batch-input.json", "batch-ledger.json", "batch", "attempts")
            require(not any((root / name).exists() for name in reserved),
                    "output_conflict", "The output directory already contains task artifacts without an operation identity")
            operation = {**identity, "operation_id": token_hex(32)}
            write_json(path, operation)
        yield operation


def utcnow():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def file_digest(path):
    with path.open("rb") as source:
        return hash_file(source, "sha256").hexdigest()


def relative_file(root, name):
    require(isinstance(name, str) and not Path(name).is_absolute(), "invalid_artifact_path", "Expected a relative artifact path")
    path = (root / name).resolve()
    require(path.is_relative_to(root) and path.is_file(), "invalid_artifact_path", f"Artifact is missing or outside its output: {name}")
    return path


def retain(root, path, raw):
    if path.exists():
        require(path.read_bytes() == raw, "evidence_changed", f"Existing evidence has different bytes: {path}")
    else:
        write_bytes(path, raw)
    return {"path": path.relative_to(root).as_posix(), "sha256": sha256(raw).hexdigest()}


def materials_identity(path):
    from region_augmentation.localization import resolve_localizations
    from region_augmentation.materials import load_materials

    raw = path.read_bytes()
    materials, digest = load_materials(path, allow_missing_spacing=True)
    require(path.read_bytes() == raw, "materials_changed", "The material manifest changed while being read")
    _, digest = resolve_localizations(materials, digest, purpose="dispatch")
    return raw, {"manifest_sha256": sha256(raw).hexdigest(), "manifest_and_source_digest": digest}


def probe(review, purpose, materials, out, binding, settings):
    expected = out / "expected-binding.json"
    write_json(expected, binding)
    command = [sys.executable, "-B", "-m", "region_augmentation", "capability", "--t2-handoff", str(review),
               "--t2-purpose", purpose, "--expected-binding", str(expected), "--materials", str(materials),
               "--out", str(out), "--method", settings["method"], "--seed", str(settings["seed"]),
               "--budget", str(settings["budget"]), "--population", str(settings["population"]), "--top-k", "1"]
    for option in GEOMETRY_ARGS:
        if settings[option] is not None:
            command.extend([f"--{option.replace('_', '-')}", str(settings[option])])
    environment = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    process = subprocess.run(command, cwd=T3_ROOT, env=environment, capture_output=True, encoding="utf-8", check=False)
    require(process.returncode == 0, "capability_failed", process.stderr.strip() or process.stdout.strip()
            or "T3 capability did not complete", exit_code=process.returncode)
    path = Path(process.stdout.strip()).resolve()
    require(path.parent == out and path.is_file(), "invalid_capability_output", "T3 did not return a report in the probe directory")
    return path


def current_confirmation(identity, task, run):
    current, binding = task["task"], run.get("binding")
    require(current["id"] == run["task_id"] == identity["task_id"] and run["id"] == identity["run_id"],
            "t2_identity_mismatch", "T2 returned a different task or run")
    revision = run["config_revision"]
    require(revision == task["revision"] == current["revision"], "stale_revision", "The modeling run belongs to an older T2 revision",
            status="stale_revision", run_revision=revision, current_revision=current["revision"])
    snapshot, confirmation = task.get("snapshot"), task.get("confirmation")
    require(snapshot and confirmation, "unconfirmed_snapshot", "The current T2 revision needs operator confirmation",
            status="waiting_confirmation")
    require(run["status"] == "completed", "run_not_completed", "The T2 modeling run has not completed",
            status="run_not_completed", run_status=run["status"], diagnostic=run.get("diagnostic"))
    require(run["result"]["modelValid"] is True, "invalid_model", "The T2 model did not pass validation",
            status="invalid_model", diagnostics=run["result"].get("diagnostics"))
    require(snapshot == run["snapshot"] and snapshot["task_id"] == identity["task_id"]
            and snapshot["config_id"] == current["config_id"] and snapshot["config_revision"] == revision
            and snapshot["confirmation_event_refs"] == [confirmation["id"]]
            and binding["task_id"] == identity["task_id"] and binding["run_id"] == identity["run_id"]
            and binding["config_revision"] == revision and binding["config_id"] == current["config_id"]
            and binding["config_digest"] == snapshot["config_digest"],
            "t2_binding_mismatch", "The modeling version and current confirmation disagree")
    engineering = current["mode"] == "fixture"
    require(current["mode"] == snapshot["mode"] == confirmation["mode"]
            and confirmation["type"] == ("fixture_preflight_confirmed" if engineering else "confirmed")
            and run["purpose"] == ("preflight" if engineering else "modeling"),
            "t2_binding_mismatch", "T2 returned inconsistent confirmation and run purposes")
    return confirmation


class TaskRun:
    def __init__(self, api, identity, root, materials, settings, review_run_id=None):
        self.api, self.identity, self.root = api, identity, root
        self.materials, self.settings = materials, settings
        self.review_run_id = review_run_id
        self.attempt = None
        self.batch = root / "batch"
        self.pin_path = root / "batch-input.json"
        self.start_path = root / "run-start.json"
        self.report = {"schema_version": "t5-task-run-1", **identity, "settings": settings, "status": "failed",
                       "materials": {"manifest": str(materials)}, "rounds": 0, "delivery_zip": None,
                       "qualified_pairs": 0, "started_at": utcnow()}
        self.began = monotonic()

    def run(self):
        try:
            self.execute()
        except RunError as error:
            self.report.update(status=error.status, reason=error.reason)
        except (OSError, ValueError, KeyError, TypeError, ImportError) as error:
            self.report.update(status="failed", reason={"code": "integration_error", "message": str(error)})
        self.report.update(finished_at=utcnow(), elapsed_seconds=monotonic() - self.began)
        if self.attempt is not None:
            write_json(self.attempt / "run-report.json", self.report)
        write_json(self.root / "run-report.json", self.report)
        return self.report

    def execute(self):
        task = self.api.get(self.api.task_path)
        run = self.api.get(self.api.run_path)
        binding = run.get("binding")
        self.report.update(binding=binding, current_revision=task["revision"])
        self.capability_state(run)
        registration = self.read_registration()
        pin = load_json(self.pin_path) if self.pin_path.exists() else None
        require(not registration or pin, "batch_evidence_missing", "The registered T5 batch is missing its original inputs and ledger",
                status="batch_evidence_missing")
        if pin:
            self.report.update(dispatch=pin["dispatch"], t2_source=pin["t2_source"], capability=pin["capability"],
                               batch_result=self.batch_result_path())
            self.report["materials"].update(pin["inputs"]["materials"])
            if registration:
                self.bind_registration(pin, registration)
        if self.review_run_id is not None:
            require(registration and pin and self.report["batch_result"], "no_rule_feedback_batch",
                    "A rule recheck requires the original registered T5 batch and its preserved evidence", status="pending_review")
            self.recheck_rules(task, pin)
            return
        if pin:
            if self.report["batch_result"] and self.recover_rule_gap(task, pin, binding):
                return
        confirmation = current_confirmation(self.identity, task, run)
        self.report["confirmation"] = confirmation
        if not self.start_path.exists():
            write_json(self.start_path, {"binding": binding, "accepted_at": utcnow()})
        accepted = load_json(self.start_path)
        require(accepted["binding"] == binding, "t2_binding_mismatch", "The output directory was started for a different T2 binding")
        self.report["accepted_at"] = accepted["accepted_at"]
        first = self.settings["first_count"]
        require(first is None or first <= run["snapshot"]["confirmed_values"]["candidateLimit"], "first_count_exceeds_limit",
                "The first-round candidate count exceeds the confirmed cumulative limit")
        raw_materials, materials = materials_identity(self.materials)
        inputs = {"binding": binding, "materials": materials, "settings": self.settings}
        self.report["materials"].update(materials)
        if pin:
            require(pin["inputs"] == inputs, "batch_inputs_changed", "Resume this batch with its original materials and settings",
                    status="batch_inputs_changed")
        self.attempt = self.root / "attempts" / canonical_digest(inputs)
        self.report["materials"]["evidence"] = retain(self.root, self.attempt / "materials.json", raw_materials)
        if pin:
            self.recheck(pin)
        else:
            pin = self.prepare_dispatch(run, confirmation, inputs)
        if registration is None:
            self.bind_registration(pin, None)
        self.run_batch(pin)

    def read_registration(self):
        saved = self.api.get(self.api.batch_path)["batch"]
        if saved is not None:
            self.report["batch_registration"] = saved
            require(saved["batch_id"] == self.identity["batch_id"] and saved["output_ref"] == str(self.root)
                    and saved["operation_id"] == self.identity["operation_id"] and saved["binding"]["run_id"] == self.identity["run_id"],
                    "t5_batch_already_bound", "This T2 confirmation already has a T5 batch. Resume it with its original run and output.",
                    status="batch_already_bound", output_ref=saved["output_ref"], batch_id=saved["batch_id"], run_id=saved["binding"]["run_id"])
        return saved

    def bind_registration(self, pin, saved):
        body = {"batchId": self.identity["batch_id"], "outputRef": str(self.root), "operationId": self.identity["operation_id"],
                "dispatchDigest": pin["dispatch"]["bundle_digest"], "inputsDigest": canonical_digest(pin["inputs"])}
        record = saved if saved is not None else self.api.post(self.api.batch_path, body)["batch"]
        expected = {"batch_id": body["batchId"], "output_ref": body["outputRef"], "operation_id": body["operationId"],
                    "dispatch_digest": body["dispatchDigest"], "inputs_digest": body["inputsDigest"],
                    "binding": pin["inputs"]["binding"]}
        require(all(record.get(key) == value for key, value in expected.items()), "t5_batch_already_bound",
                "T2 has different inputs registered for this batch", status="batch_already_bound", batch=record)
        self.report["batch_registration"] = record

    def prepare_dispatch(self, run, confirmation, inputs):
        binding, materials = inputs["binding"], inputs["materials"]
        engineering = run["purpose"] == "preflight"
        purpose = "preflight" if engineering else "review"
        source = self.api.handoff(purpose)
        source_document = json_object(source, f"T2 {purpose}")
        require(source_document.get("binding") == binding and source_document.get("purpose") == purpose
                and source_document.get("confirmation") == confirmation and source_document.get("generation_ready") is False,
                "t2_binding_mismatch", f"T2 returned a different {purpose} source version")
        review = self.attempt / f"t2-{purpose}-{sha256(source).hexdigest()}.json"
        self.report["t2_source"] = {"purpose": purpose, **retain(self.root, review, source)}

        if not engineering and not run["generation_ready"] and self.previously_passed(run):
            self.capability_state(run)
            raise RunError("dispatch_revoked", "dispatch_revoked", "The current T2 capability result withdrew generation readiness")
        if engineering or not run["generation_ready"]:
            run = self.submit_probe(run, review, purpose, materials)
            if engineering:
                raise RunError("engineering_only", "engineering_only", "T2 archived the engineering preflight capability report")
            if not run["generation_ready"]:
                raise RunError("capability_incomplete", "generation_not_ready", "T2 requires complete verified capability coverage",
                               coverage=self.report["capability"].get("coverage"))

        dispatch = self.current_dispatch()
        document = json_object(dispatch, "T2 dispatch")
        digest = sha256(dispatch).hexdigest()
        path = self.attempt / f"t2-dispatch-{digest}.json"
        receipt = {"bundle_digest": document.get("bundle_digest"), **retain(self.root, path, dispatch)}
        self.report["dispatch"] = receipt
        view = self.read_dispatch(path, binding)
        scope = view["dispatchScope"]
        require(scope["materials"] == materials and scope["method"] == self.settings["method"]
                and all(scope["settings"][name] == value for name, value in self.geometry_settings().items()),
                "dispatch_inputs_mismatch", "The current T2 dispatch covers different materials, method or deformation settings",
                status="dispatch_inputs_mismatch", tested_materials=scope["materials"], tested_settings=scope["settings"])
        evidence = view["capabilityEvidence"]
        if self.report.get("capability", {}).get("sha256") != evidence["sha256"]:
            self.archive_capability(evidence, binding)
        pin = {"inputs": inputs, "dispatch": receipt, "binding": view["binding"], "capability": self.report["capability"],
               "t2_source": self.report["t2_source"]}
        write_json(self.pin_path, pin)
        return pin

    def geometry_settings(self):
        return {name: self.settings[arg] for arg, name in GEOMETRY_ARGS.items() if self.settings[arg] is not None}

    @staticmethod
    def previously_passed(run):
        return any(item["disposition"] == "pass" and item["engineering_only"] is False for item in run["capability_reports"])

    def capability_state(self, run):
        digest = run["current_capability_report_sha256"]
        effective = next((item for item in run["capability_reports"] if item["sha256"] == digest), None)
        self.report["current_capability"] = {"status": run["capability_status"], "sha256": digest,
                                             "generation_ready": run["generation_ready"], "report": effective}

    def submit_probe(self, initial, review, purpose, materials):
        # The source digest separates probes if the server's serialization changes.
        out = self.attempt / f"probe-{file_digest(review)}"
        files = list(out.glob("capability-*.json"))
        require(len(files) <= 1, "ambiguous_probe", "There is more than one capability report in this attempt")
        path = files[0] if files else probe(review, purpose, self.materials, out, initial["binding"], self.settings)
        raw = path.read_bytes()
        report, digest = json_object(raw, "T3 capability report"), sha256(raw).hexdigest()
        source = report.get("t2_handoff", {})
        settings_match = {"method": self.settings["method"], "seed": self.settings["seed"],
                          "budget": self.settings["budget"], "population_size": self.settings["population"],
                          "top_k": 1, **self.geometry_settings()}
        require(report.get("binding") == {**initial["binding"], "bundle_digest": load_json(review)["bundle_digest"]}
                and source.get("purpose") == purpose and source.get("sha256") == file_digest(review)
                and report.get("materials") == materials and path.name == f"capability-{digest}.json"
                and all(report.get("settings", {}).get(key) == value for key, value in settings_match.items()),
                "capability_binding_mismatch", "The T3 capability report differs from the current source, materials or settings")
        self.report["probe"] = {"path": path.relative_to(self.root).as_posix(), "sha256": digest}
        latest = self.api.get(self.api.run_path)
        if latest["generation_ready"] and purpose == "review":
            self.capability_state(latest)
            return latest
        if purpose == "review" and self.previously_passed(latest):
            self.capability_state(latest)
            raise RunError("dispatch_revoked", "dispatch_revoked", "The current T2 capability result withdrew generation readiness")
        revision = initial["binding"]["config_revision"]
        if any(item["sha256"] == digest for item in latest["capability_reports"]):
            saved = next(item for item in latest["capability_reports"] if item["sha256"] == digest)
        else:
            route = f"{self.api.capability_path}?revision={revision}"
            response = json_object(self.api.request("POST", route, raw), "T2 capability receipt")
            saved, latest = response["report"], response["run"]
        require(saved["sha256"] == digest and saved["source_sha256"] == source["sha256"],
                "capability_binding_mismatch", "T2 recorded a different capability report or source")
        self.archive_capability(saved, initial["binding"], expected_report=raw, expected_source=review.read_bytes())
        self.capability_state(latest)
        return latest

    def archive_capability(self, summary, binding, *, expected_report=None, expected_source=None):
        digest, source_digest = summary["sha256"], summary["source_sha256"]
        require(re.fullmatch(r"[a-f0-9]{64}", digest) and re.fullmatch(r"[a-f0-9]{64}", source_digest),
                "invalid_capability_receipt", "T2 returned an invalid capability or source digest")
        route = f"{self.api.capability_path}/{digest}"
        report = self.api.request("GET", route)
        source = self.api.request("GET", f"{route}/source")
        source_document = json_object(source, "T2 archived capability source")
        require(sha256(report).hexdigest() == digest and sha256(source).hexdigest() == source_digest
                and (expected_report is None or expected_report == report) and (expected_source is None or expected_source == source)
                and source_document.get("binding") == binding and source_document.get("purpose") == summary["source_purpose"],
                "capability_archive_mismatch", "T2 returned a different capability report or source archive")
        self.report["capability"] = {"sha256": digest, "source_sha256": source_digest, "disposition": summary["disposition"],
                                     "coverage": summary["coverage"], "outcomes": summary["outcomes"],
                                     "report": retain(self.root, self.attempt / f"capability-{digest}.json", report),
                                     "source": retain(self.root, self.attempt / f"t2-capability-source-{source_digest}.json", source)}

    def current_dispatch(self):
        try:
            return self.api.handoff("dispatch")
        except T2HTTPError as error:
            if error.code == "generation_not_ready":
                raise RunError("dispatch_revoked", "dispatch_revoked", "T2 denied current generation dispatch",
                               t2=error.reason) from error
            raise

    @staticmethod
    def read_dispatch(path, binding):
        from region_augmentation.rules import read_t2

        view = read_t2(path, purpose="dispatch", expected_binding=binding)
        require(view.get("generationReady") is True and view.get("engineeringOnly") is False
                and view.get("capabilityStatus") == "pass" and view.get("dispatchScope") and view.get("capabilityEvidence"),
                "invalid_dispatch", "T2 dispatch did not provide verified formal capability scope")
        return view

    def recheck(self, pin):
        ledger = self.batch / "t3" / "ledger.sqlite"
        marker = self.root / "batch-ledger.json"
        if marker.exists():
            require(ledger.is_file(), "batch_evidence_missing", "Restore the original T3 ledger to resume this registered batch",
                    status="batch_evidence_missing")
        elif ledger.is_file():
            write_json(marker, {"path": ledger.relative_to(self.root).as_posix(), "binding": pin["binding"]})
        dispatch = pin["dispatch"]
        require(sha256(self.current_dispatch()).hexdigest() == dispatch["sha256"], "dispatch_changed",
                "The current T2 dispatch differs from the dispatch bound to this batch", status="dispatch_changed")
        require(file_digest(relative_file(self.root, dispatch["path"])) == dispatch["sha256"], "evidence_changed",
                "The archived T2 dispatch changed on disk")
        require(materials_identity(self.materials)[1] == pin["inputs"]["materials"], "materials_changed",
                "The material manifest or a source changed during this batch", status="batch_inputs_changed")

    def batch_result_path(self):
        result = self.batch / "batch-result.json"
        return result.relative_to(self.root).as_posix() if result.is_file() else None

    def run_batch(self, pin):
        if __package__:
            from .task_batch import run_batch
        else:
            from task_batch import run_batch

        self.report.update(t2_source=pin["t2_source"], capability=pin["capability"], dispatch=pin["dispatch"])
        self.recheck(pin)
        settings = {key: self.settings[key] for key in SEARCH_ARGS}
        result = run_batch(dispatch=relative_file(self.root, pin["dispatch"]["path"]), materials=self.materials, out=self.batch,
                           batch_id=self.identity["batch_id"], recheck=lambda: self.recheck(pin), **settings)
        self.report["batch_result"] = self.batch_result_path()
        self.recheck(pin)
        self.apply_batch(result, pin)
        if result["status"] == "rule_gap":
            self.submit_feedback(self.api.get(self.api.task_path), result, pin)

    def apply_batch(self, result, pin):
        require(result["binding"] == pin["binding"] and result["batch_id"] == self.identity["batch_id"],
                "batch_binding_mismatch", "The batch result belongs to a different task or dispatch")
        self.report.update(status=result["status"], rounds=result["rounds"], counts=result.get("counts"),
                           stop_reason=result.get("stop_reason"), delivery_status=result.get("delivery_status"),
                           distribution=result.get("distribution", []))
        if result.get("t4_report"):
            self.report["t4_report"] = relative_file(self.batch, result["t4_report"]).relative_to(self.root).as_posix()
        if result.get("medical_review"):
            review = result["medical_review"].copy()
            for key in ("manifest", "previous_report", "t3_status", "state", "out"):
                review[key] = (Path(self.batch.name) / review[key]).as_posix()
            self.report["medical_review"] = review
        if result.get("evidence_zip") is not None:
            archive = relative_file(self.batch, result["evidence_zip"])
            check = relative_file(self.batch, result["delivery_check"])
            checked = load_json(check)
            checksum = file_digest(archive)
            require(checked["binding"] == pin["binding"] and checked["batch_id"] == self.identity["batch_id"]
                    and checked["engineering_only"] is False and checked["selected_count"] == result["qualified_pairs"]
                    and checked["archive_sha256"] == checksum,
                    "invalid_delivery", "Delivery readback differs from the active task, version or qualified-pair count")
            rel = archive.relative_to(self.root).as_posix()
            self.report.update(evidence_zip=rel, evidence_sha256=checksum, delivery_check=check.relative_to(self.root).as_posix(),
                               qualified_pairs=checked["selected_count"])
            if result["delivery_zip"] is not None:
                require(result["delivery_zip"] == result["evidence_zip"], "invalid_delivery", "Delivery and readback ZIP differ")
                archive_key = "partial_delivery_zip" if result["status"] in {"rule_gap", "pending_review"} else "delivery_zip"
                self.report[archive_key] = rel
                self.report.update(delivery_sha256=checksum, metrics=self.delivery_metrics(checksum, checked["selected_count"]))

    def delivery_metrics(self, checksum, qualified):
        path = self.batch / "delivery-metrics.json"
        if path.is_file():
            prior = load_json(path)
            if (prior["delivery_sha256"], prior["unique_qualified_pairs"]) == (checksum, qualified):
                return prior
        accepted_at, verified_at = self.report["accepted_at"], utcnow()
        elapsed = (datetime.fromisoformat(verified_at) - datetime.fromisoformat(accepted_at)).total_seconds()
        value = {"scope": "accepted_confirmed_t2_run_to_verified_delivery", "accepted_at": accepted_at,
                 "verified_at": verified_at, "elapsed_seconds": elapsed, "unique_qualified_pairs": qualified,
                 "qualified_pairs_per_second": qualified / elapsed if elapsed > 0 else None, "delivery_sha256": checksum}
        write_json(path, value)
        return value

    def recover_rule_gap(self, task, pin, binding):
        result = load_json(self.batch / "batch-result.json")
        if result["status"] != "rule_gap":
            return False
        require(pin["inputs"]["binding"] == binding, "t2_binding_mismatch", "Saved rule feedback belongs to another T2 version")
        require(pin["inputs"]["settings"] == self.settings and materials_identity(self.materials)[1] == pin["inputs"]["materials"],
                "batch_inputs_changed", "Resume this batch with its original materials and settings", status="batch_inputs_changed")
        self.report.update(t2_source=pin["t2_source"], capability=pin["capability"],
                           accepted_at=load_json(self.start_path)["accepted_at"])
        self.apply_batch(result, pin)
        self.submit_feedback(task, result, pin)
        return True

    def submit_feedback(self, task, result, pin):
        if result["stop_reason"] == "unsupported_reading_output":
            self.report.update(status="unsupported_reading_output", reason={
                "code": "unsupported_reading_output", "message": "Choose a supported T4 output format in the T2 task configuration",
                "details": result["summary"].get("shortfall_reasons", []),
            })
            return
        binding = pin["inputs"]["binding"]
        reports = []
        self.report["rule_feedback"] = reports
        for row in result["feedback"]:
            body = row.get("t2_request")
            require(row.get("task_id") == self.identity["task_id"] and row.get("generation_binding") == pin["binding"]
                    and row.get("review_binding") == pin["binding"] and body and body.get("reportRef") == row.get("report_ref")
                    and body.get("revision") == binding["config_revision"] and body.get("generationRunId") == binding["run_id"]
                    and body.get("reviewedRunId") == binding["run_id"] and body.get("rulesVersion") == binding["rules_version"],
                    "feedback_binding_mismatch", "T4 rule feedback belongs to a different task, run or rule version")
            report = {"status": "pending_confirmation", "report_ref": row["report_ref"], "t2_request": body}
            if row.get("screening_report"):
                file = relative_file(self.batch, row["screening_report"])
                report["screening_report"] = {"path": file.relative_to(self.root).as_posix(), "sha256": file_digest(file)}
            reports.append(report)
        require(reports, "missing_rule_feedback", "The T4 rule gap has no feedback records", status="pending_review")
        receipts = {item["report_ref"]: item for item in task["feedback"]}
        pending = [report["t2_request"] for report in reports if report["report_ref"] not in receipts]
        revision = binding["config_revision"]
        if pending and task["revision"] == revision:
            self.recheck(pin)
            try:
                accepted = self.api.post(f"{self.api.task_path}/feedback/batch", {"revision": revision, "reports": pending})["reports"]
                require({item["report_ref"] for item in accepted} == {body["reportRef"] for body in pending},
                        "feedback_receipt_mismatch", "T2 did not return receipts for the complete feedback batch")
            except T2HTTPError as error:
                if error.code != "stale_revision":
                    raise
            task = self.api.get(self.api.task_path)
            receipts = {item["report_ref"]: item for item in task["feedback"]}
        for report in reports:
            body = report["t2_request"]
            receipt = receipts.get(report["report_ref"])
            if receipt is not None:
                self.check_feedback_receipt(receipt, body, binding)
                report.update(status="accepted", receipt=receipt)
        self.report.update(status="waiting_confirmation", current_revision=task["revision"],
                           reason={"code": "rule_review_required", "message": "T4 requires an operator to review the rules and confirm a revision"})

    @staticmethod
    def check_feedback_receipt(receipt, body, binding):
        fields = {"report_ref": "reportRef", "candidate_ref": "candidateRef", "tendency_id": "tendencyId",
                  "original_text": "originalText", "difference": "difference", "rule_id": "ruleId"}
        require(receipt.get("task_id") == binding["task_id"] and receipt.get("generation_binding") == binding
                and receipt.get("reviewed_binding") == binding and receipt.get("intake_status") == "hold_requested"
                and all(receipt.get(out) == body.get(source) for out, source in fields.items()),
                "feedback_receipt_mismatch", "T2 returned a different rule feedback receipt")

    def recheck_rules(self, task, pin):
        if __package__:
            from .check_delivery import T4, upstream
        else:
            from check_delivery import T4, upstream

        batch = load_json(self.batch / "batch-result.json")
        require(batch["status"] == "rule_gap" and batch["feedback"], "no_rule_feedback_batch",
                "The archived T5 batch has no same-version T4 rule feedback", status="pending_review")
        old = pin["inputs"]["binding"]
        reviewer = T2Client(self.api.url, old["task_id"], self.review_run_id)
        run = reviewer.get(reviewer.run_path)
        confirmation = current_confirmation({**self.identity, "run_id": self.review_run_id}, task, run)
        binding = run["binding"]
        require(binding["config_revision"] > old["config_revision"] and binding["rules_version"] != old["rules_version"],
                "unchanged_rules", "Select a later operator-confirmed modeling run with changed rules", status="waiting_confirmation")
        self.report.update(settings=pin["inputs"]["settings"], accepted_at=load_json(self.start_path)["accepted_at"])
        original_materials = self.root / "attempts" / canonical_digest(pin["inputs"]) / "materials.json"
        self.report["materials"] = {**pin["inputs"]["materials"], "evidence": {
            "path": original_materials.relative_to(self.root).as_posix(), "sha256": file_digest(original_materials),
        }}
        self.apply_batch(batch, pin)
        self.submit_feedback(task, batch, pin)
        receipts = {entry["receipt"]["id"]: entry["receipt"] for entry in self.report["rule_feedback"] if entry["status"] == "accepted"}
        require(receipts, "recheck_not_ready", "T2 must first archive the original rule feedback", status="waiting_confirmation")

        raw = reviewer.handoff("review")
        document = json_object(raw, "T2 revised review")
        require(document["binding"] == binding and document["purpose"] == "review" and document["confirmation"] == confirmation,
                "t2_binding_mismatch", "T2 returned a different revised review")
        binding = {**binding, "bundle_digest": document["bundle_digest"]}
        directory = self.root / "rechecks" / sha256(raw).hexdigest()
        source = directory / "t2-review.json"
        self.report["recheck_source"] = {**retain(self.root, source, raw), "binding": binding, "confirmation": confirmation}
        evidence = {row["t4_report"]: row for row in batch["round_evidence"]}
        report_refs = {record["report_ref"] for record in receipts.values()}
        report_paths = dict.fromkeys(item["screening_report"] for item in batch["feedback"] if item["report_ref"] in report_refs)
        self.report["rechecks"] = []
        for report_path in report_paths:
            row = evidence[report_path]
            manifest = relative_file(self.batch, row["t3_manifest"])
            require(file_digest(manifest) == row["t3_manifest_sha256"], "evidence_changed", "The original T3 manifest changed")
            original = relative_file(self.batch, report_path)
            revised = directory / f"t4-round-{row['round_number']}.json"
            if not revised.exists():
                upstream(T4, "dataset_curation", "screen", "--manifest", manifest, "--previous-report", original,
                         "--revised-rule-source", source, "--out", revised)
            result = load_json(revised)
            require(result["binding"] == pin["binding"] and result["review_binding"] == binding
                    and result["manifest_sha256"] == row["t3_manifest_sha256"],
                    "recheck_binding_mismatch", "T4 recheck differs from the original batch or revised rules")
            current_confirmation({**self.identity, "run_id": self.review_run_id}, reviewer.get(reviewer.task_path), run)
            for item in result["rechecks"]:
                stored = self.register_recheck(item, receipts, pin["binding"], binding)
                self.report["rechecks"].append({**stored, "path": revised.relative_to(self.root).as_posix(), "sha256": file_digest(revised)})
        require(self.report["rechecks"], "no_rule_rechecks", "T4 did not produce a recheck for the earlier candidate", status="pending_review")
        self.report.pop("reason", None)
        self.report.update(status="rule_recheck_completed", review_run_id=self.review_run_id)

    def register_recheck(self, item, receipts, generation, review):
        feedback = receipts[item["feedback_id"]]
        require(item["candidate_id"] == feedback["candidate_ref"] and item["feedback_ref"] == feedback["report_ref"]
                and item["generation_binding"] == generation and item["review_binding"] == review,
                "recheck_binding_mismatch", "T4 recheck did not bind the original candidate and revised rule version")
        route = f"{self.api.task_path}/feedback/{feedback['id']}/rechecks"
        bound = self.api.post(route, {"runId": review["run_id"]})
        review_version = {key: value for key, value in review.items() if key != "bundle_digest"}
        require(bound["recheck_binding"] == review_version and bound["candidate_ref"] == feedback["candidate_ref"],
                "recheck_binding_mismatch", "T2 accepted a recheck for different rules or candidate")
        body = item["t2_report"]
        record = self.api.post(f"{route}/{bound['id']}/reports", body)
        require(record["binding"] == review_version and record["report_ref"] == body["reportRef"]
                and record["outcome"] == body["outcome"], "recheck_receipt_mismatch", "T2 returned a different T4 recheck receipt")
        return {"feedback_id": feedback["id"], "candidate_id": item["candidate_id"], "screening_status": item["screening_status"],
                "binding": bound, "receipt": record}


def bounded_int(minimum):
    def parse(text):
        try:
            value = int(text)
            if minimum <= value <= 2**53 - 1:
                return value
        except ValueError:
            pass
        raise ArgumentTypeError(f"expected an integer from {minimum} through {2**53 - 1}")
    return parse


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--t2-url", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--run-id", required=True, help="existing, completed T2 modeling run")
    parser.add_argument("--materials", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="dedicated output directory for this task, run and batch")
    parser.add_argument("--batch-id", help="defaults to t5-<run-id>")
    parser.add_argument("--method", choices=("mhoa", "mscea", "hybrid"), default="mscea")
    parser.add_argument("--seed", type=bounded_int(0), default=11)
    parser.add_argument("--budget", type=bounded_int(1), default=60)
    parser.add_argument("--population", type=bounded_int(1), default=10)
    parser.add_argument("--first-count", type=bounded_int(1))
    parser.add_argument("--controls", type=bounded_int(3), help="control points used by the T3 capability probe")
    parser.add_argument("--margin-px", type=bounded_int(1), help="T3 capability probe margin in pixels")
    parser.add_argument("--max-displacement-px", type=bounded_int(1), help="T3 capability probe displacement in pixels")
    parser.add_argument("--review-run-id", help="a newer confirmed T2 run for rechecking the original batch's rule feedback")
    args = parser.parse_args(argv)
    try:
        require(all(value is None or re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in (args.task_id, args.run_id, args.review_run_id)),
                "invalid_t2_id", "Use the task and modeling run IDs returned by T2")
        require(args.batch_id is None or (bool(args.batch_id.strip()) and len(args.batch_id) <= 256),
                "invalid_batch_id", "Batch ID must contain 1 through 256 characters")
        api = T2Client(args.t2_url, args.task_id, args.run_id)
        identity = {"t2_url": api.url, "task_id": args.task_id, "run_id": args.run_id,
                    "batch_id": args.batch_id or f"t5-{args.run_id}"}
        settings = {key: getattr(args, key) for key in (*SEARCH_ARGS, *GEOMETRY_ARGS)}
        root = args.out.resolve()
        with locked_operation(root, identity) as operation:
            report = TaskRun(api, operation, root, args.materials.resolve(), settings, review_run_id=args.review_run_id).run()
    except (RunError, OSError, ValueError) as error:
        print(f"T5: {error}", file=sys.stderr)
        return 2
    print(root / "run-report.json")
    if report["status"] == "failed":
        print(f"T5: {report['reason']['message']}", file=sys.stderr)
        return 2
    return 0 if report["delivery_zip"] or report["status"] in {"delivered", "rule_recheck_completed"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
