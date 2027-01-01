"""Managed HTTP deployments. Saving a draft never launches a worker."""

from __future__ import annotations

from typing import Any, Literal

import httpx
from pydantic import Field, field_validator, model_validator

from .._base_client import AsyncHTTPClient, SyncHTTPClient
from .._exceptions import APIResponseValidationError
from .._uuid import normalize_uuid
from ..types.serverless import _PublicModel, draft_name, trim_name
from ..types.serverless import profile_id as check_profile

_PREFIX = "/serverless/deployments"
Action = Literal["queue", "resume", "pause", "delete"]


class ManagedProfile(_PublicModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    model: str = Field(min_length=1)
    gpu_name: str = Field(min_length=1)
    cost_per_hour: float = Field(gt=0, allow_inf_nan=False)
    storage_cost_per_hour: float = Field(ge=0, allow_inf_nan=False)


class ManagedCatalog(_PublicModel):
    runtime_available: bool
    profiles: list[ManagedProfile]

    @model_validator(mode="after")
    def valid_profiles(self) -> ManagedCatalog:
        if (
            (self.runtime_available and not self.profiles)
            or len({p.id for p in self.profiles}) != len(self.profiles)
            or any(p.storage_cost_per_hour > p.cost_per_hour for p in self.profiles)
        ):
            raise ValueError("Invalid runtime profiles")
        return self


def _catalog(response: httpx.Response) -> ManagedCatalog:
    try:
        return ManagedCatalog.model_validate(response.json())
    except ValueError as exc:
        raise APIResponseValidationError("Invalid managed deployment catalog") from exc


class ManagedDeployment(_PublicModel):
    id: str
    name: str = Field(min_length=1)
    profile_id: str = Field(min_length=1)
    model_name: str = Field(min_length=1)
    status: str = Field(min_length=1)
    operation_status: str | None
    cost_per_hour: float = Field(ge=0, allow_inf_nan=False)
    storage_cost_per_hour: float = Field(ge=0, allow_inf_nan=False)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return normalize_uuid(value, "deployment ID")

    @property
    def endpoint_url(self) -> str:
        return "https://platform.qcloud.host/api/v1/serverless/" + self.id


class ManagedDeploymentList(_PublicModel):
    data: list[ManagedDeployment]

    @model_validator(mode="after")
    def unique_ids(self) -> ManagedDeploymentList:
        if len({row.id for row in self.data}) != len(self.data):
            raise ValueError("Duplicate deployment IDs")
        return self


def _rows(response: httpx.Response) -> ManagedDeploymentList:
    try:
        return ManagedDeploymentList.model_validate(response.json())
    except ValueError as exc:
        raise APIResponseValidationError("Invalid deployment list") from exc


def _row(
    response: httpx.Response,
    expected: str | None = None,
    draft: dict[str, Any] | None = None,
) -> ManagedDeployment:
    try:
        payload = response.json()
        row = ManagedDeployment.model_validate(
            payload.get("data") if isinstance(payload, dict) else None
        )
        if expected and row.id != expected:
            raise ValueError("Wrong deployment")
        if draft and (
            row.name != draft["name"] or row.profile_id != draft["profile_id"]
        ):
            raise ValueError("Wrong draft")
        return row
    except ValueError as exc:
        raise APIResponseValidationError("Invalid managed deployment response") from exc


def _draft(name: str, profile_id: str, request_id: str, idle: int) -> dict[str, Any]:
    if not isinstance(name, str) or type(idle) is not int or not 60 <= idle <= 3600:
        raise ValueError("Invalid deployment name or idle timeout")
    return {
        "name": draft_name(trim_name(name)),
        "profile_id": check_profile(profile_id),
        "idle_timeout_seconds": idle,
        "client_request_id": normalize_uuid(request_id, "client_request_id"),
    }


def _action(
    action: Action, request_id: str, total: float | None, storage: float | None
) -> dict[str, Any]:
    body = {
        "action": action,
        "client_request_id": normalize_uuid(request_id, "client_request_id"),
    }
    if action in ("queue", "resume"):
        if (
            type(total) not in (int, float)
            or total is None
            or not 0 < total <= 1100
            or type(storage) not in (int, float)
            or storage is None
            or not 0 <= storage <= 100
        ):
            raise ValueError("Explicit total and storage hourly caps required")
        return {
            **body,
            "max_total_hourly_cost": total,
            "max_storage_hourly_cost": storage,
        }
    if action not in ("pause", "delete"):
        raise ValueError("Invalid deployment action")
    return body


class ManagedDeployments:
    def __init__(self, client: SyncHTTPClient) -> None:
        self._client = client

    def catalog(self, *, timeout: float | None = None) -> ManagedCatalog:
        return _catalog(
            self._client._request("GET", "/serverless/catalog", timeout=timeout)
        )

    def list(self, *, timeout: float | None = None) -> ManagedDeploymentList:
        return _rows(self._client._request("GET", _PREFIX, timeout=timeout))

    def retrieve(self, id: str, *, timeout: float | None = None) -> ManagedDeployment:
        id = normalize_uuid(id, "deployment ID")
        return _row(
            self._client._request("GET", _PREFIX + "/" + id, timeout=timeout), id
        )

    def create(
        self,
        *,
        name: str,
        profile_id: str,
        client_request_id: str,
        idle_timeout_seconds: int = 300,
        timeout: float | None = None,
    ) -> ManagedDeployment:
        body = _draft(name, profile_id, client_request_id, idle_timeout_seconds)
        return _row(
            self._client._request(
                "POST", _PREFIX, body=body, max_retries=0, timeout=timeout
            ),
            draft=body,
        )

    def action(
        self,
        id: str,
        *,
        action: Action,
        client_request_id: str,
        max_total_hourly_cost: float | None = None,
        max_storage_hourly_cost: float | None = None,
        timeout: float | None = None,
    ) -> ManagedDeployment:
        id = normalize_uuid(id, "deployment ID")
        body = _action(
            action, client_request_id, max_total_hourly_cost, max_storage_hourly_cost
        )
        return _row(
            self._client._request(
                "PATCH",
                _PREFIX + "/" + id + "/status",
                body=body,
                max_retries=0,
                timeout=timeout,
            ),
            id,
        )


class AsyncManagedDeployments:
    def __init__(self, client: AsyncHTTPClient) -> None:
        self._client = client

    async def catalog(self, *, timeout: float | None = None) -> ManagedCatalog:
        return _catalog(
            await self._client._request("GET", "/serverless/catalog", timeout=timeout)
        )

    async def list(self, *, timeout: float | None = None) -> ManagedDeploymentList:
        return _rows(await self._client._request("GET", _PREFIX, timeout=timeout))

    async def retrieve(
        self, id: str, *, timeout: float | None = None
    ) -> ManagedDeployment:
        id = normalize_uuid(id, "deployment ID")
        return _row(
            await self._client._request("GET", _PREFIX + "/" + id, timeout=timeout), id
        )

    async def create(
        self,
        *,
        name: str,
        profile_id: str,
        client_request_id: str,
        idle_timeout_seconds: int = 300,
        timeout: float | None = None,
    ) -> ManagedDeployment:
        body = _draft(name, profile_id, client_request_id, idle_timeout_seconds)
        return _row(
            await self._client._request(
                "POST", _PREFIX, body=body, max_retries=0, timeout=timeout
            ),
            draft=body,
        )

    async def action(
        self,
        id: str,
        *,
        action: Action,
        client_request_id: str,
        max_total_hourly_cost: float | None = None,
        max_storage_hourly_cost: float | None = None,
        timeout: float | None = None,
    ) -> ManagedDeployment:
        id = normalize_uuid(id, "deployment ID")
        body = _action(
            action, client_request_id, max_total_hourly_cost, max_storage_hourly_cost
        )
        return _row(
            await self._client._request(
                "PATCH",
                _PREFIX + "/" + id + "/status",
                body=body,
                max_retries=0,
                timeout=timeout,
            ),
            id,
        )
