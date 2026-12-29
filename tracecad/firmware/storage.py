"""Account firmware storage interfaces."""

from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from tracecad.identity import accounting
from tracecad.identity.scoped_store import ScopedStore

Project = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
ScenarioId = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")]


class ClearRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    project: Project
    ids: Annotated[list[RunId], Field(min_length=1, max_length=100)]


class StorageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: Project
    scenario_id: ScenarioId | None = None


def _account_store(store):
    if not isinstance(store, ScopedStore):
        raise ValueError("firmware storage requires an account store")  # noqa: TRY004


def register_tools(expose, store, *, hosted: bool) -> None:
    @expose
    def firmware_storage(name: str, scenario_id: str | None = None) -> dict:
        """Read storage totals; owners can also see disposable records and scenario estimates."""
        _account_store(store)
        request = StorageRequest(name=name, scenario_id=scenario_id)
        return accounting.firmware_storage(store, request.name, scenario_id=request.scenario_id)

    @expose
    def firmware_storage_clear(name: str, ids: list[str]) -> dict:
        """Delete 1–100 disposable records in one project, only as its owner."""
        _account_store(store)
        request = ClearRequest(project=name, ids=ids)
        return accounting.firmware_storage(store, request.project, ids=request.ids)


def install(app, store) -> None:
    def require_account_store():
        if not isinstance(store, ScopedStore):
            raise HTTPException(status_code=503, detail="Firmware storage requires an account store")

    @app.get("/api/account/firmware-storage")
    def firmware_storage():
        require_account_store()
        return accounting.firmware_storage(store)

    @app.post("/api/account/firmware-storage/clear")
    def firmware_storage_clear(request: ClearRequest):
        require_account_store()
        return accounting.firmware_storage(store, request.project, ids=request.ids)
