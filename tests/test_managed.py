import json
from uuid import uuid4

import httpx
import pytest
from qcloud_ai import APIResponseValidationError, AsyncQCloud, QCloud
from qcloud_ai.types.generation import GenerationBilling

DRAFT = {
    "name": "Text worker",
    "profile_id": "managed-text",
    "client_request_id": str(uuid4()),
}
ROW = dict(
    **DRAFT,
    id=str(uuid4()),
    status="draft",
    model_name="test/model",
    operation_status=None,
    cost_per_hour=1.02,
    storage_cost_per_hour=0.02,
    endpoint_url="https://provider.invalid",
    provider_id=123,
)


def test_managed_draft_and_quote():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"data": ROW})

    with QCloud(
        api_key="fixture",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as client:
        api = client.serverless.deployments
        row = api.create(**DRAFT)
        assert (
            row.endpoint_url
            == "https://platform.qcloud.host/api/v1/serverless/" + ROW["id"]
        )
        assert not hasattr(row, "provider_id")
        assert (
            json.loads(calls[0].content)["client_request_id"]
            == DRAFT["client_request_id"]
        )
        with pytest.raises(APIResponseValidationError):
            api.retrieve(str(uuid4()))
        with pytest.raises(ValueError):
            api.action(row.id, action="queue", client_request_id=str(uuid4()))
        assert len(calls) == 2
        launch = {
            "action": "queue",
            "client_request_id": str(uuid4()),
            "max_total_hourly_cost": 1.02,
            "max_storage_hourly_cost": 0.02,
        }
        api.action(row.id, **launch)
        assert calls[2].method == "PATCH" and json.loads(calls[2].content) == launch


@pytest.mark.asyncio
async def test_async_draft_and_duplicate_list():
    def handler(request):
        return httpx.Response(
            200, json={"data": [ROW, ROW] if request.method == "GET" else ROW}
        )

    async with AsyncQCloud(
        api_key="fixture",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    ) as client:
        api = client.serverless.deployments
        row = await api.create(**DRAFT)
        assert row.id == ROW["id"]
        with pytest.raises(APIResponseValidationError):
            await api.list()


def test_public_billing_has_no_required_internal_multiplier():
    assert (
        GenerationBilling(
            mode="metered", status="settled", currency="USD", cost_usd=0.012
        ).cost_usd
        == 0.012
    )


@pytest.mark.asyncio
async def test_catalog_distinguishes_private_preview_from_invalid_or_duplicate_profiles():
    profile = {
        "id": DRAFT["profile_id"],
        "name": "Text worker",
        "model": "test/model",
        "gpu_name": "L40S",
        "cost_per_hour": 1.02,
        "storage_cost_per_hour": 0.02,
        "template_hash": "private",
    }
    data = {"runtime_available": False, "profiles": []}

    def handler(request):
        return httpx.Response(200, json=data)

    async with AsyncQCloud(
        api_key="fixture",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    ) as client:
        api = client.serverless.deployments
        assert (await api.catalog()).profiles == []
        data["runtime_available"] = True
        for invalid in (
            [],
            [profile, profile],
            [dict(profile, storage_cost_per_hour=1.03)],
        ):
            data["profiles"] = invalid
            with pytest.raises(APIResponseValidationError):
                await api.catalog()
        data["profiles"] = [profile]
        assert not hasattr((await api.catalog()).profiles[0], "template_hash")
