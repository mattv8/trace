"""Same-origin HTTP interface to the project store."""

import hmac
import json
import os
import re
import sqlite3
import tempfile
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlsplit

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from . import fabrication, field_batch, lab, lab_evidence, lab_runs, review
from .engine import FabricationProfile, FabricationScope
from .identity.context import current
from .lab_runs import answers
from .lab_runs.rows import TooManyWaiting
from .lab_runs.running import IdTaken
from .lab_runs.texts import invalid_text
from .onboarding import api_onboarding_payload
from .sim import diagnostic_suite
from .store import RevisionConflict

if TYPE_CHECKING:
    from tracecad.store import Store

MAX_BODY_BYTES = 65536
MAX_LAB_RUN_BYTES = 256 * 1024  # 4096 generator points of full precision take about 200 kB.
MAX_SNAPSHOT_BYTES = 1024 * 1024
ACCOUNT_SIGN_IN_REQUIRED = "Sign in to Trace in the browser. Agents use the MCP tools instead, which need no key."
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
JOB_ID = re.compile(r"^[0-9a-f]{32}$")
MEDIA_TYPES = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".glb": "model/gltf-binary",
    ".json": "application/json",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
}


class FabricationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected: str = Field(pattern=r"^[0-9a-f]{32}$")
    profile: FabricationProfile
    scope: FabricationScope
    vendor: str | None = None


class LabLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_seconds: Annotated[Any, AfterValidator(lab_runs.checked_limit)]
    run: str | None = None
    raise_only: StrictBool = False


class SuiteEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec: dict
    expected_digest: str | None = None
    note: str | None = None


class SuiteCopy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_revision: str
    expected_digest: str | None = None
    note: str | None = None


class SuiteRestore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_digest: str
    expected_digest: str | None = None
    note: str | None = None


def create_app(store: "Store", token: str | None, *, identity_db: str | None = None, sim_worker: bool = False) -> FastAPI:
    from tracecad import field_store, project_notes, system_notes
    from tracecad.firmware import owners, runs
    from tracecad.firmware.routes import install as install_firmware
    from tracecad.firmware.routes import upload_refusal
    from tracecad.firmware.uploads import (
        UPLOAD_TOKEN_HEADER,
        FirmwareUploadStore,
        UploadAuthError,
        is_upload_path,
        sweep_staging,
    )
    from tracecad.hosted_mcp import create_hosted_mcp
    from tracecad.identity import routes, snapshot_tickets
    from tracecad.identity.oauth import public_origin
    from tracecad.jobs import Jobs
    from tracecad.parts import create_lookup

    raw_store = store
    if identity_db is not None:
        from tracecad.identity import accounting, auth, db, oauth
        from tracecad.identity import projects as project_identity
        from tracecad.identity.context import bind
        from tracecad.identity.scoped_store import ScopedStore

        store = ScopedStore(raw_store)
    own_runs = lab_runs.runs_of(raw_store) if getattr(raw_store, "root", None) is not None else None
    if own_runs is not None:
        own_runs.serve(identity_db, sim_worker=sim_worker)
    jobs = Jobs(store)
    summary_jobs = Jobs(raw_store)
    lookup = create_lookup()
    upload_store = FirmwareUploadStore()
    mcp, mcp_app = create_hosted_mcp(store, lookup=lookup, upload_store=upload_store)

    @asynccontextmanager
    async def lifespan(app):
        if getattr(raw_store, "root", None) is not None:
            await run_in_threadpool(sweep_staging, raw_store.root)
        if identity_db is not None:
            await run_in_threadpool(owners.expect_lists, raw_store.root)
            accounting.insist_in_background(partial(accounting.write_all_owner_lists, identity_db, raw_store))
        elif token is not None:
            await run_in_threadpool(owners.write_no_accounts, raw_store.root)
        if own_runs is not None:
            await run_in_threadpool(own_runs.settle_at_start)
        from .lab_runs import receipts

        async with mcp.session_manager.run():
            with receipts.settling(raw_store, identity_db if sim_worker else None):
                yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    allowed_hosts = {"localhost", "127.0.0.1", "::1"}
    try:
        configured_origin = public_origin()
    except RuntimeError:
        configured_origin = None
    configured_host = urlsplit(configured_origin).hostname if configured_origin else None
    if configured_host is not None:
        allowed_hosts.add(configured_host)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        with field_store.worker_solver(raw_store if sim_worker else None):
            return await handle_request(request, call_next)

    async def handle_request(request: Request, call_next):
        host = request.headers.get("host", "")
        try:
            parsed = urlsplit(f"//{host}")
            valid_host = (
                parsed.hostname in allowed_hosts
                and parsed.username is None
                and parsed.password is None
                and parsed.path == ""
                and parsed.query == ""
                and parsed.fragment == ""
                and (parsed.port is None or 0 < parsed.port <= 65535)
            )
        except ValueError:
            valid_host = False
        if not valid_host:
            return JSONResponse({"detail": "Invalid host"}, status_code=400)

        # PostgreSQL text cannot contain NUL characters.
        if "\x00" in request.scope["path"] and request.scope["path"].startswith("/api/"):
            return JSONResponse({"detail": "Not found"}, status_code=404)

        is_mcp = request.url.path == "/mcp" or request.url.path.startswith("/mcp/")
        if is_mcp or request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            expected = configured_origin if parsed.hostname == configured_host else f"{request.url.scheme}://{host}"
            if (origin and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "Cross-origin request denied"}, status_code=403)

        # The router matches the scope path; URL parsing would drop tabs and line breaks from it.
        is_firmware_upload = is_upload_path(request.scope["path"]) is not None and request.method in {"POST", "PUT"}
        has_upload_token = UPLOAD_TOKEN_HEADER in request.headers
        if has_upload_token and ("trace_session" in request.cookies or request.headers.get("authorization", "")
                                 or snapshot_tickets.HEADER in request.headers):
            return JSONResponse({"detail": "Mixed credentials denied"}, status_code=403,
                                headers={"Cache-Control": "no-store"})
        if has_upload_token and not is_firmware_upload:
            return upload_refusal(request, UploadAuthError(401, "upload-invalid", "Invalid upload token"))
        if is_firmware_upload and not has_upload_token:
            return upload_refusal(request, UploadAuthError(
                401, "upload-invalid", "Upload token required. Prepare an upload with firmware_upload_prepare."))

        is_api = request.url.path == "/api" or request.url.path.startswith("/api/")
        public_health = request.url.path == "/api/health/ready" and request.method in {"GET", "HEAD"}
        local_mode = identity_db is None and request.url.path == "/api/auth/me" and request.method == "GET"
        protected = (is_api and not public_health and not local_mode) or is_mcp
        if identity_db is not None and protected:
            authorization = request.headers.get("authorization", "")
            has_cookies = "trace_session" in request.cookies
            if (authorization and has_cookies) or (is_mcp and has_cookies):
                return JSONResponse({"detail": "Mixed credentials denied"}, status_code=403)
            if is_api and authorization:
                return JSONResponse({"detail": ACCOUNT_SIGN_IN_REQUIRED}, status_code=401)
            if (is_api and not is_firmware_upload and request.method not in {"GET", "HEAD", "OPTIONS"}
                    and request.headers.get("x-trace-request") != "1"):
                return JSONResponse({"detail": "Request verification required"}, status_code=403)
            anonymous = (
                (request.url.path in {"/api/auth/me", "/api/auth/github/callback"} and request.method == "GET")
                or (request.url.path in {"/api/auth/login", "/api/auth/accept", "/api/auth/reset", "/api/auth/reset-status",
                                         "/api/auth/forgot-password", "/api/auth/github/start"}
                    and request.method == "POST")
            )
            try:
                if is_mcp:
                    principal = await run_in_threadpool(oauth.authenticate, identity_db, request)
                elif is_firmware_upload:
                    principal = await run_in_threadpool(upload_store.authenticate_middleware, identity_db, request)
                elif snapshot_tickets.HEADER in request.headers:
                    principal = await run_in_threadpool(snapshot_tickets.authenticate, identity_db, request)
                else:
                    principal = await run_in_threadpool(auth.authenticate, identity_db, request)
                if principal is None and not anonymous:
                    if is_mcp:
                        return JSONResponse({"detail": "Unauthorized"}, status_code=401,
                                            headers={"WWW-Authenticate": oauth.challenge(request)})
                    return JSONResponse({"detail": ACCOUNT_SIGN_IN_REQUIRED}, status_code=401)
                # Tabs share one session: a page of one account must not act for another that signed in later.
                account = request.headers.get("x-trace-account")
                if account is not None and (principal is None or account != principal.user_id):
                    return JSONResponse({"detail": ACCOUNT_SIGN_IN_REQUIRED}, status_code=401)
                with bind(principal):
                    response = await call_next(request)
                    response.headers["Cache-Control"] = "no-store"
                    return response
            except UploadAuthError as error:
                return upload_refusal(request, error)
            except psycopg.Error:
                return JSONResponse({"detail": "Identity service unavailable"}, status_code=503)
        if is_firmware_upload:
            try:
                upload_store.verify_token_mode(request)
            except UploadAuthError as error:
                return upload_refusal(request, error)
        elif protected and (token is not None or is_mcp):
            authorization = request.headers.get("authorization", "")
            supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
            if not token or not hmac.compare_digest(supplied.encode(), token.encode()):
                return JSONResponse(
                    {"detail": "Unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
                )
        return await call_next(request)

    @app.exception_handler(FileNotFoundError)
    async def not_found(request: Request, exc: FileNotFoundError):
        detail = str(exc) if isinstance(exc, field_store.ResultDiagnostic) else "Not found"
        return JSONResponse({"detail": detail}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid_request(request: Request, exc: ValueError):
        return JSONResponse({"detail": "Invalid request"}, status_code=400)

    @app.exception_handler(PermissionError)
    async def forbidden(request: Request, exc: PermissionError):
        return JSONResponse({"detail": "Forbidden"}, status_code=403)

    @app.exception_handler(psycopg.Error)
    async def identity_unavailable(request: Request, exc: psycopg.Error):
        return JSONResponse({"detail": "Identity service unavailable"}, status_code=503)

    @app.exception_handler(sqlite3.OperationalError)
    @app.exception_handler(answers.Unavailable)
    async def busy(request: Request, exc: Exception):
        return JSONResponse({"detail": str(exc if isinstance(exc, answers.Unavailable) else answers.Unavailable())}, status_code=503)

    @app.exception_handler(RuntimeError)
    async def conflict(request: Request, exc: RuntimeError):
        return JSONResponse({"detail": "Request could not be completed"}, status_code=409)

    @app.get("/api/health/ready")
    def health():
        try:
            raw_store.list()
            if hasattr(raw_store, "root"):
                with tempfile.TemporaryFile(dir=raw_store.root) as probe:
                    probe.write(b"ready")
                    probe.flush()
            if identity_db is not None:
                db.check(identity_db)
        except (OSError, ValueError, psycopg.Error):
            return JSONResponse({"status": "not ready"}, status_code=503, headers={"Cache-Control": "no-store"})
        return JSONResponse(
            {"status": "ready", "release": os.getenv("TRACE_RELEASE", "")},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/projects")
    def projects():
        result = []
        for project in store.list_with_sharing() if hasattr(store, "list_with_sharing") else store.list():
            try:
                preview = summary_jobs.preview_summary(project["name"], project["revision"])
            except (FileNotFoundError, PermissionError):
                continue
            result.append({**project, "preview": preview})
        return result

    @app.get("/api/onboarding")
    def onboarding():
        hosted_token = token or ("accounts" if identity_db is not None else None)
        return JSONResponse(api_onboarding_payload(store, hosted_token), headers={"Cache-Control": "no-store"})

    @app.post("/api/snapshots")
    async def snapshot(request: Request):
        if not token and identity_db is None:
            raise HTTPException(status_code=404, detail="Not found")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_SNAPSHOT_BYTES:
                raise HTTPException(status_code=413, detail="Request too large")
            body.extend(chunk)
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Invalid request") from None
        if (
            not isinstance(data, dict)
            or set(data) != {"design", "expected"}
            or not isinstance(data["design"], dict)
            or (data["expected"] is not None and not isinstance(data["expected"], str))
        ):
            raise HTTPException(status_code=400, detail="Invalid request")
        return await run_in_threadpool(store.save, data["design"], data["expected"])

    @app.get("/api/projects/{name}")
    def project(name: str):
        return inspected_project(name)

    @app.get("/api/projects/{name}/revisions/{revision}")
    def revision(name: str, revision: str):
        return inspected_project(name, revision)

    @app.get("/api/projects/{name}/review")
    def project_review(name: str, revision: str | None = None):
        return review.read(store, jobs, name, revision)

    @app.get("/api/projects/{name}/release-decisions")
    def release_decisions_read(name: str, revision: str | None = None):
        from . import release_decisions

        if identity_db is not None:
            project_identity.authorize(name, "read")
        return release_decisions.read(jobs, name, revision)

    @app.post("/api/projects/{name}/release-decisions")
    async def release_decisions_write(name: str, request: Request):
        from . import release_decisions

        try:
            data = json.loads(await limited_body(request, MAX_BODY_BYTES))
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Invalid request") from None
        decision_keys = {"expected", "fingerprint", "item_id", "kind", "reason"}
        withdrawal_keys = {"expected", "fingerprint", "withdraw"}
        if (not isinstance(data, dict) or set(data) not in (decision_keys, withdrawal_keys)
                or any(not isinstance(value, str) or not value.strip() for value in data.values())
                or ("kind" in data and data["kind"] not in {"bypass", "risk", "false_positive", "override"})):
            raise HTTPException(status_code=400, detail="Invalid request")
        if identity_db is not None:
            await run_in_threadpool(project_identity.authorize, name, "write")
        if "withdraw" in data:
            return await run_in_threadpool(release_decisions.withdraw, jobs, name, data["expected"],
                                           data["fingerprint"], data["withdraw"], agent=False)
        return await run_in_threadpool(release_decisions.decide, jobs, name, data["expected"],
                                       data["fingerprint"], data["item_id"], data["kind"], data["reason"],
                                       agent=False)

    def inspected_project(name: str, revision: str | None = None) -> dict:
        project_data = store.inspect(name, revision, include_revision_created_at=True)
        project_data["project_notes"] = project_notes.summary(store, name)
        return jobs.refreshed(project_data)

    @app.post("/api/projects/{name}/fabrication")
    async def fabrication_edit(name: str, request: Request):
        body = await limited_body(request, MAX_BODY_BYTES)
        payload = checked(lambda: FabricationEdit.model_validate_json(body))

        def save():
            try:
                if identity_db is not None:
                    project_identity.authorize(name, "write")
                fabrication.save_target(store, jobs, name, payload.expected, payload.profile, payload.scope, payload.vendor)
                return inspected_project(name)
            except RevisionConflict:
                raise HTTPException(status_code=409, detail="Manufacturing target conflict") from None

        return await run_in_threadpool(save)

    @app.get("/api/projects/{name}/board-candidates")
    def board_candidates(name: str, revision: str):
        return {"candidates": jobs.candidates(name, revision)}

    @app.get("/api/projects/{name}/lab")
    def lab_profile(name: str, revision: str | None = None):
        selected = public_lab_revision(name, revision, readonly=True)
        return lab.inspect_lab(store, name, selected)

    def public_lab_revision(name: str, revision: str | None, *, readonly: bool = False) -> str:
        inspect = store.inspect_readonly if readonly and hasattr(store, "inspect_readonly") else store.inspect
        project = inspect(name, revision)
        spec = project["design"].get("simulation_spec") or {}
        if any(binding["model"].startswith("private-") for binding in spec.get("bindings", {}).values()):
            raise ValueError("Private models are not available through HTTP")
        return project["revision"]

    @app.get("/api/projects/{name}/revisions/{revision}/diagnostic-suite")
    def suite_read(name: str, revision: str):
        return diagnostic_suite.current(store, name, public_lab_revision(name, revision))

    @app.get("/api/projects/{name}/revisions/{revision}/diagnostic-suite/history")
    def suite_history(name: str, revision: str):
        return {"history": diagnostic_suite.history(store, name, public_lab_revision(name, revision))}

    def suite_write(name: str, revision: str, operation, inputs):
        try:
            selected = public_lab_revision(name, revision)
            if identity_db is not None:
                project_identity.authorize(name, "write")
            if isinstance(inputs, SuiteCopy):
                inputs = inputs.model_copy(update={"from_revision": public_lab_revision(name, inputs.from_revision)})
            return operation(store, name, selected, **inputs.model_dump())
        except RevisionConflict:
            raise HTTPException(status_code=409, detail="Diagnostic suite conflict") from None
        except ValueError as error:
            raise HTTPException(status_code=400, detail=invalid_text(error)) from None

    @app.put("/api/projects/{name}/revisions/{revision}/diagnostic-suite")
    async def suite_apply(name: str, revision: str, request: Request):
        body = await limited_body(request, MAX_LAB_RUN_BYTES)
        return await run_in_threadpool(suite_write, name, revision, diagnostic_suite.apply,
                                       checked(lambda: SuiteEdit.model_validate_json(body)))

    @app.post("/api/projects/{name}/revisions/{revision}/diagnostic-suite/copy")
    async def suite_copy(name: str, revision: str, request: Request):
        body = await limited_body(request, MAX_BODY_BYTES)
        return await run_in_threadpool(suite_write, name, revision, diagnostic_suite.copy_from,
                                       checked(lambda: SuiteCopy.model_validate_json(body)))

    @app.post("/api/projects/{name}/revisions/{revision}/diagnostic-suite/restore")
    async def suite_restore(name: str, revision: str, request: Request):
        body = await limited_body(request, MAX_BODY_BYTES)
        return await run_in_threadpool(suite_write, name, revision, diagnostic_suite.restore,
                                       checked(lambda: SuiteRestore.model_validate_json(body)))

    @app.get("/api/projects/{name}/lab/results")
    def lab_results_list(name: str):
        from . import lab_results

        return {"results": field_store.with_states(store, name, lab_results.list_results(store, name))}

    @app.get("/api/projects/{name}/lab/results/{result_id}")
    def lab_result(name: str, result_id: str):
        from . import lab_results

        return lab_results.get_result(store, name, known_result(result_id))

    def known_result(result_id: str) -> str:
        if re.fullmatch(r"[0-9a-f]{64}", result_id) is None:
            raise HTTPException(status_code=404, detail="Not found")
        return result_id

    def authorize_run(name: str) -> None:
        if identity_db is not None:
            project_identity.authorize(name, "run")

    @app.get("/api/projects/{name}/campaigns")
    def campaigns(name: str, revision: str):
        from .sim.campaigns import listed

        return {"campaigns": listed(store, name, revision)}

    @app.post("/api/projects/{name}/campaigns/{id}/run")
    async def run_campaign(name: str, id: str):
        from .sim.campaigns import run_batch

        await answers.look(authorize_run, name)
        return await run_batch(store, name, id, source="page")

    def binary(content: bytes) -> Response:
        return Response(content, media_type="application/octet-stream",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @app.get("/api/projects/{name}/lab/results/{result_id}/fields")
    def lab_fields(name: str, result_id: str):
        return field_store.state(store, name, known_result(result_id))

    @app.post("/api/projects/{name}/lab/results/{result_id}/fields")
    async def lab_fields_start(name: str, result_id: str, request: Request):
        body = await limited_body(request, MAX_BODY_BYTES)

        def start() -> dict:
            authorize_run(name)
            try:
                return field_store.start(store, name, known_result(result_id), json.loads(body or b"{}"))
            except field_store.InvalidOptions as error:
                # A person needs to know which option is wrong, and the options hold nothing secret.
                raise HTTPException(status_code=400, detail=str(error)) from None
            except field_store.ExplicitWaitingCapacity as error:
                raise HTTPException(status_code=409, detail=str(error)) from None
            except RecursionError:
                raise HTTPException(status_code=400, detail="options: nested too deeply") from None

        return await run_in_threadpool(start)

    def batch_call(operation) -> dict:
        try:
            return operation()
        except ValueError as error:
            raise HTTPException(status_code=400, detail=invalid_text(error)) from None
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Not found") from None

    def batch_request(body: bytes) -> dict:
        """A JSON object of the three batch fields, each of its declared type. Nothing else reaches the storage layer."""
        data = checked(lambda: json.loads(body or b"{}"))
        if not isinstance(data, dict) or set(data) - {"results", "batch_id", "options"}:
            raise HTTPException(status_code=400, detail="Invalid request")
        results, batch_id, options = data.get("results"), data.get("batch_id"), data.get("options")
        well_formed = (
            (results is None or (isinstance(results, list) and all(isinstance(item, str) for item in results)))
            and (batch_id is None or (isinstance(batch_id, str) and re.fullmatch(r"[0-9a-f]{32}", batch_id) is not None))
            and (options is None or isinstance(options, dict))
        )
        if not well_formed:
            raise HTTPException(status_code=400, detail="Invalid request")
        return {"results": results, "batch_id": batch_id, "options": options}

    @app.post("/api/projects/{name}/lab/fields/batch")
    async def lab_fields_batch_submit(name: str, request: Request):
        body = await limited_body(request, MAX_BODY_BYTES)

        def submit() -> dict:
            authorize_run(name)
            fields = batch_request(body)
            return batch_call(lambda: field_batch.submit_or_resume(store, name, fields["results"],
                                                                   batch_id=fields["batch_id"], options=fields["options"]))

        return await run_in_threadpool(submit)

    @app.get("/api/projects/{name}/lab/fields/batch/{batch_id}")
    def lab_fields_batch_status(name: str, batch_id: str):
        if re.fullmatch(r"[0-9a-f]{32}", batch_id) is None:
            raise HTTPException(status_code=404, detail="Not found")
        inspect = getattr(store, "inspect_readonly", store.inspect)
        inspect(name)

        def status() -> dict:
            try:
                return field_batch.status(store, name, batch_id)
            except ValueError as error:
                # field_batch reports an unknown batch as a ValueError; for a person it is simply not found.
                if str(error) == "Copper Fields batch not found":
                    raise HTTPException(status_code=404, detail="Not found") from None
                raise

        return batch_call(status)

    @app.post("/api/projects/{name}/lab/results/{result_id}/fields/stop")
    def lab_fields_stop(name: str, result_id: str):
        authorize_run(name)
        member = current()
        return field_store.stop(store, name, known_result(result_id), member and member.user_id)

    @app.get("/api/projects/{name}/lab/results/{result_id}/fields/data")
    def lab_fields_data(name: str, result_id: str, data_id: str | None = None):
        return binary(field_store.data(store, name, known_result(result_id), data_id))

    @app.get("/api/projects/{name}/lab/results/{result_id}/traces")
    def lab_traces(name: str, result_id: str, data_id: str | None = None):
        return field_store.traces(store, name, known_result(result_id), data_id)

    @app.get("/api/projects/{name}/lab/results/{result_id}/traces/{trace_id:path}")
    def lab_trace(name: str, result_id: str, trace_id: str, data_id: str | None = None):
        return binary(field_store.trace(store, name, known_result(result_id), trace_id, data_id))

    @app.get("/api/projects/{name}/lab/results/{result_id}/impedance")
    def lab_impedance(name: str, result_id: str, net: str, data_id: str | None = None):
        return field_store.impedance(store, name, known_result(result_id), net, data_id)

    @app.post("/api/projects/{name}/lab/results/{result_id}/impedance")
    def lab_impedance_start(name: str, result_id: str, net: str, data_id: str | None = None):
        authorize_run(name)
        try:
            return field_store.start_impedance(store, name, known_result(result_id), net, data_id)
        except field_store.FieldsNotReady as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

    @app.get("/api/projects/{name}/lab/firmware")
    def firmware_evidence(name: str, revision: str | None = None):
        return lab_evidence.firmware_view(store, name, revision)

    @app.get("/api/projects/{name}/lab/pin-traces/{sha256:path}")
    def firmware_pin_trace(name: str, sha256: str, revision: str | None = None):
        if re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
            raise HTTPException(status_code=400, detail="Invalid request")
        try:
            return lab_evidence.pin_trace_view(store, name, sha256, revision)
        except lab_evidence.UnreadablePinTrace:
            raise HTTPException(status_code=422, detail="Unreadable pin trace") from None

    @app.post("/api/projects/{name}/lab")
    async def lab_run(name: str, request: Request, wait: float = answers.MAX_WAIT_SECONDS):
        until = answers.deadline(wait)
        body = await limited_body(request, MAX_LAB_RUN_BYTES)

        def order():
            inputs = checked(lambda: lab.Run.model_validate_json(body))
            selected = public_lab_revision(name, inputs.revision)
            if sim_worker or inputs.id is not None:  # Also before an answer that starts nothing.
                authorize_run(name)
            return lab.order(store, name, inputs.model_copy(update={"revision": selected}), source="page")

        with real_conflicts():
            run, run_id = await answers.start(store, order, until)
        if run is not None and run.state == "done":
            return run.report
        if run is not None and run.error is not None:
            raise HTTPException(status_code=400, detail=invalid_text(run.error))
        described = await answers.look(lambda: answers.described(answers.public_row(store, name, run_id)))
        return JSONResponse({"run": described}, status_code=202)

    @contextmanager
    def real_conflicts():
        """These refusals are written for the person who asked."""
        try:
            yield
        except (TooManyWaiting, IdTaken) as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except answers.InvalidSettings as error:
            raise HTTPException(status_code=400, detail=str(error)) from None

    def checked(read):
        try:
            return read()
        except ValueError as error:
            raise HTTPException(status_code=400, detail=invalid_text(error)) from None

    async def limited_body(request: Request, most: int) -> bytes:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > most:
                raise HTTPException(status_code=413, detail="Request too large")
            body.extend(chunk)
        return bytes(body)

    def readable(name: str) -> None:
        """Strangers and unknown projects get 404, as everywhere."""
        if not store.evidence_dir(name).parent.is_dir():
            raise FileNotFoundError(name)

    def known_run(name: str, run_id: str) -> dict:
        if not JOB_ID.fullmatch(run_id) and runs.plain_id(run_id) is None:
            raise FileNotFoundError(run_id)
        return answers.public_row(store, name, run_id)

    @app.get("/api/projects/{name}/lab/runs")
    async def lab_open_runs(name: str):
        def listed() -> dict:
            readable(name)
            return answers.listing(store, name, with_private=False)

        return await answers.look(listed)

    @app.get("/api/projects/{name}/lab/runs/{run_id}")
    async def lab_run_state(name: str, run_id: str):
        def found() -> dict:
            readable(name)
            row = known_run(name, run_id)
            report = answers.report_of(store, name, row) if row.get("report_until") else None
            return {"run": answers.described(row), **({"report": report} if report else {})}

        return await answers.look(found)

    @app.post("/api/projects/{name}/lab/runs/{run_id}/stop")
    async def lab_run_stop(name: str, run_id: str):
        def allowed() -> None:
            readable(name)
            authorize_run(name)
            known_run(name, run_id)

        await answers.look(allowed)
        row = await answers.stop(store, name, run_id)
        return {"run": await answers.look(answers.described, row)}

    @app.post("/api/projects/{name}/lab/limit")
    async def lab_limit(name: str, request: Request):
        body = await limited_body(request, MAX_BODY_BYTES)

        def change() -> dict:
            readable(name)
            authorize_run(name)
            wanted = checked(lambda: LabLimit.model_validate_json(body))
            if wanted.run is not None:
                known_run(name, wanted.run)
            return answers.change_limit(store, name, wanted.max_seconds, wanted.run, raise_only=wanted.raise_only)

        return await answers.look(change)

    @app.get("/api/projects/{name}/first-article")
    def first_article(name: str, revision: str | None = None):
        return jobs.first_article_review(name, revision)

    @app.post("/api/projects/{name}/first-article")
    async def approve_first_article(name: str, request: Request):
        data = json.loads(await limited_body(request, MAX_BODY_BYTES))
        if (not isinstance(data, dict) or set(data) != {"expected", "fingerprint"}
                or not isinstance(data["expected"], str) or not JOB_ID.fullmatch(data["expected"])
                or not isinstance(data["fingerprint"], str) or not re.fullmatch("[0-9a-f]{64}", data["fingerprint"])):
            raise HTTPException(status_code=400, detail="Invalid first-article proposal")
        return await run_in_threadpool(jobs.approve_first_article, name, data["expected"], data["fingerprint"])

    @app.post("/api/projects/{name}/jobs")
    async def submit_job(name: str, request: Request):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="Request too large")
            body.extend(chunk)
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Invalid request") from None
        if (
            not isinstance(data, dict)
            or set(data) - {"release"} != {"revision", "kind"}
            or not isinstance(data["revision"], str)
            or not 1 <= len(data["revision"]) <= 128
            or data["kind"] not in ("preview", "checks", "manufacturing")
            or ("release" in data and (data["kind"] != "manufacturing" or data["release"] not in ("production", "first_article")))
        ):
            raise HTTPException(status_code=400, detail="Invalid request")
        if data.get("release") == "first_article":
            return await run_in_threadpool(jobs.submit, name, data["revision"], data["kind"], release="first_article")
        return await run_in_threadpool(jobs.submit, name, data["revision"], data["kind"])

    @app.post("/api/projects/{name}/jobs/{job_id}/retry")
    async def retry_job(name: str, job_id: str):
        if identity_db is not None:
            await run_in_threadpool(project_identity.authorize, name, "write")
        return await run_in_threadpool(jobs.retry_transient, name, job_id)

    @app.get("/api/projects/{name}/jobs/{job_id}/files/{filename}")
    def artifact(name: str, job_id: str, filename: str):
        from fastapi.responses import StreamingResponse
        from starlette.background import BackgroundTask

        from tracecad.manufacturing import FIRST_ARTICLE_SUBMISSION, SUBMISSION

        if not JOB_ID.fullmatch(job_id) or not SAFE_NAME.fullmatch(filename) or ".." in filename:
            raise HTTPException(status_code=404, detail="Not found")
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Cache-Control": "no-store",
        }
        if filename in (SUBMISSION, FIRST_ARTICLE_SUBMISSION):
            handle = jobs.open_submission(name, job_id) if filename == SUBMISSION else jobs.open_submission(name, job_id, filename)

            async def chunks():
                try:
                    while chunk := await run_in_threadpool(handle.read, 64 * 1024):
                        yield chunk
                finally:
                    handle.close()

            try:
                headers["Content-Length"] = str(os.fstat(handle.fileno()).st_size)
                headers["Content-Disposition"] = f'attachment; filename="{filename}"'
                return StreamingResponse(chunks(), media_type=MEDIA_TYPES[".zip"], headers=headers,
                                         background=BackgroundTask(handle.close))
            except BaseException:
                handle.close()
                raise
        path = jobs.file(name, job_id, filename)
        return FileResponse(
            path,
            media_type=MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream"),
            filename=filename,
            headers=headers,
        )

    routes.install(app, identity_db)
    from tracecad.firmware.storage import install as install_storage
    from tracecad.git_tracking import install as install_git_tracking

    install_git_tracking(app, store, hosted=(token is not None or identity_db is not None))
    project_notes.install(app, store)
    system_notes.install(app, store)
    install_firmware(app, store, "hosted" if token is not None or identity_db is not None else "local",
                     identity_db is not None, lookup=lookup, upload_store=upload_store)
    if identity_db is not None:
        install_storage(app, store)
        project_identity.install(app, raw_store)
        accounting.install(app, raw_store)
        oauth.install(app, identity_db)
    app.router.routes.extend(mcp_app.routes)
    dist = Path(__file__).resolve().parent.parent / "apps" / "web" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    return app
