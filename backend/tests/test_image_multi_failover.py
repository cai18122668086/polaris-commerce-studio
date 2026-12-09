"""Ordered image failover accounts (POLARIS_IMAGE_FAILOVER_ROUTES)."""

from __future__ import annotations

import asyncio
import base64
import json
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app.config import Settings, parse_image_failover_routes
from app.provider import ProviderOutcome
from app.xinghe_agent import (
    ImageEditRequest,
    TengliOpenAICompatibleGateway,
    XingheAgentError,
    _image_not_accepted,
    build_tengli_gateway,
)

PRIMARY = "https://image-primary.example/v1/images/edits"
YY = "https://yy.example/v1/images/edits"
OO = "https://oo.example/v1/images/edits"
OVERLOADED = {"error": {"message": "system memory overloaded", "type": "server_error"}}
NO_ACCOUNTS = {"error": {"message": "No available compatible accounts", "code": ""}}


def _png(size: str) -> str:
    width, height = (int(v) for v in size.split("x"))
    buffer = BytesIO()
    Image.new("RGB", (width, height), (9, 9, 9)).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


class Script:
    """Answers each image POST from a per-host script; records every call."""

    def __init__(self, **by_host: list[Any]) -> None:
        self.by_host = {host: list(steps) for host, steps in by_host.items()}
        self.calls: list[dict[str, Any]] = []

    async def post_json(self, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        raise AssertionError("planner not expected")

    async def post_multipart(self, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        self.calls.append(kwargs)
        host = kwargs["url"].split("/")[2].split(".")[0]
        steps = self.by_host.get(host) or ["ok"]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if isinstance(step, BaseException):
            raise step
        if step == "ok":
            size = dict(kwargs["fields"])["size"]
            return 200, {"id": f"{host}-req", "data": [{"b64_json": _png(size)}]}
        return step

    @property
    def urls(self) -> list[str]:
        return [call["url"] for call in self.calls]


def _not_dispatched() -> XingheAgentError:
    error = XingheAgentError("PROVIDER_TRANSPORT_FAILED", "refused", retryable=True)
    error.request_dispatched = False
    return error


def _routes_json(tmp_path: Path, **extra: Any) -> str:
    (tmp_path / "yy.key").write_text("yy-key\n")
    (tmp_path / "oo.key").write_text("oo-key\n")
    return json.dumps(
        [
            {
                "name": "yy",
                "base_url": "https://yy.example",
                "api_key_file": str(tmp_path / "yy.key"),
                "model": "gpt-image-2.5-flare",
                "concurrency": 8,
                **extra,
            },
            {
                "name": "ooapi",
                "base_url": "https://oo.example/",
                "api_key_file": str(tmp_path / "oo.key"),
                "model": "gpt-image-2",
                "concurrency": 2,
            },
        ]
    )


def _settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        analysis_api_key="text-key",
        analysis_base_url="https://text.example",
        tengli_api_key="relay-key",
        tengli_base_url="https://relay.example",
        image_api_key="image-primary-key",
        image_base_url="https://image-primary.example",
        image_model="gpt-image-2.5-flare",
        **overrides,
    )


def _gateway(transport: Script, settings: Settings) -> TengliOpenAICompatibleGateway:
    gateway = build_tengli_gateway(settings)
    gateway.transport = transport
    return gateway


def _request(**overrides: Any) -> ImageEditRequest:
    values: dict[str, Any] = dict(
        workspace_id="ws",
        job_id="job",
        job_item_id="item",
        attempt_id="attempt",
        page_number=1,
        group_key="main",
        sources=(),
        prompt="Red mug hero",
        quality="high",
        idempotency_key="idem-1",
        size="1024x1024",
        single_dispatch=True,
    )
    values.update(overrides)
    return ImageEditRequest(**values)


@pytest.fixture(autouse=True)
def _fake_redis(monkeypatch: pytest.MonkeyPatch):
    import fakeredis

    capacity = fakeredis.FakeRedis()
    monkeypatch.setattr("app.image_capacity.Redis.from_url", lambda *a, **k: capacity)
    return capacity


# -- defaults -------------------------------------------------------------


@pytest.mark.parametrize("enabled", [False, True])
def test_unset_variable_keeps_the_legacy_routes(enabled: bool) -> None:
    gateway = _gateway(Script(), _settings(replica_image_failover_enabled=enabled))
    assert Settings.model_fields["image_failover_routes"].default == ""
    expected = ("primary", "image-failover") if enabled else ("primary",)
    assert gateway.image_route_names() == expected
    assert tuple(r.name for r in gateway._image_routes()) == expected


def test_configured_routes_replace_the_self_hosted_relay(tmp_path: Path) -> None:
    gateway = _gateway(
        Script(),
        _settings(
            replica_image_failover_enabled=True,
            image_failover_routes=_routes_json(tmp_path),
        ),
    )
    assert gateway.image_route_names() == ("primary", "yy", "ooapi")
    # Masked repair / revision fingerprints keep the one exact primary account.
    assert [r.name for r in gateway._image_routes()] == ["primary"]
    assert all(
        "relay.example" not in r.image_base_url for r in gateway._edit_image_routes()
    )


def test_per_route_concurrency_queues(tmp_path: Path) -> None:
    gateway = _gateway(
        Script(),
        _settings(
            task_runner="tengli",
            image_failover_routes=_routes_json(tmp_path),
        ),
    )
    queues = gateway._image_route_queues
    assert set(queues) == {"yy", "ooapi"}
    assert (queues["yy"].limit, queues["ooapi"].limit) == (8, 2)
    assert queues["yy"].key != queues["ooapi"].key
    assert queues["yy"].key.startswith("polaris:image-capacity:backup:")


# -- switching rules ------------------------------------------------------


@pytest.mark.parametrize(
    "refusal",
    [
        (503, OVERLOADED),
        (503, NO_ACCOUNTS),
        (502, {"error": {"message": "No available compatible accounts"}}),
        (429, {"error": {"code": "rate_limit_exceeded"}}),
        (500, {"error": {"message": "system memory overloaded"}}),
        (500, {"error": {"message": "当前分组上游负载已饱和，请稍后再试"}}),
        (401, {"error": {"message": "Invalid token"}}),
        (400, {"error": {"code": "model_not_found", "message": "no such model"}}),
        "not-dispatched",
    ],
)
def test_single_dispatch_moves_on_when_the_account_did_not_take_the_job(
    tmp_path: Path, refusal: Any
) -> None:
    step = _not_dispatched() if refusal == "not-dispatched" else refusal
    transport = Script(**{"image-primary": [step]})
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    result = asyncio.run(gateway.edit(_request()))
    assert result.outcome == ProviderOutcome.SUCCEEDED
    assert transport.urls == [PRIMARY, YY]
    assert transport.calls[1]["headers"]["Authorization"] == "Bearer yy-key"
    assert transport.calls[1]["headers"]["Idempotency-Key"] == "idem-1"
    attempts = result.raw_usage["metrics"]["provider_attempts"]
    assert [a["route"] for a in attempts] == ["primary", "yy"]


@pytest.mark.parametrize(
    "unknown",
    [
        (504, {"error": {"message": "Gateway Timeout"}}),
        (500, {"error": {"message": "internal error"}}),
        XingheAgentError("PROVIDER_TRANSPORT_FAILED", "read timeout", retryable=True),
    ],
)
def test_accepted_but_unknown_outcome_is_never_resent(
    tmp_path: Path, unknown: Any
) -> None:
    transport = Script(**{"image-primary": [unknown]})
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    result = asyncio.run(gateway.edit(_request()))
    assert transport.urls == [PRIMARY]
    assert result.outcome == ProviderOutcome.OUTCOME_UNKNOWN
    assert result.retryable is False


def test_content_refusal_and_text_reply_never_switch(tmp_path: Path) -> None:
    for body in (
        {"error": {"code": "content_policy_violation", "message": "blocked"}},
        {"error": {"code": "upstream_text_reply", "type": "invalid_request_error"}},
    ):
        transport = Script(**{"image-primary": [(400, body)]})
        gateway = _gateway(
            transport, _settings(image_failover_routes=_routes_json(tmp_path))
        )
        result = asyncio.run(gateway.edit(_request()))
        assert transport.urls == [PRIMARY]
        assert result.outcome == ProviderOutcome.FAILED


def test_routes_follow_order_and_apply_their_own_fields(tmp_path: Path) -> None:
    transport = Script(
        **{
            "image-primary": [(503, OVERLOADED)],
            "yy": [(429, {"error": {"message": "Too many requests"}})],
        }
    )
    routes = _routes_json(
        tmp_path,
        size_map={"1024x1024": "1024x1536"},
        quality_map={"high": "medium"},
        omit_fields=["input_fidelity"],
    )
    gateway = _gateway(transport, _settings(image_failover_routes=routes))
    result = asyncio.run(gateway.edit(_request()))
    assert result.outcome == ProviderOutcome.SUCCEEDED
    assert transport.urls == [PRIMARY, YY, OO]
    primary, yy, oo = (dict(call["fields"]) for call in transport.calls)
    assert (
        primary["model"] == "gpt-image-2.5-flare"
        and primary["input_fidelity"] == "high"
    )
    assert (yy["model"], yy["size"], yy["quality"]) == (
        "gpt-image-2.5-flare",
        "1024x1536",
        "medium",
    )
    assert "input_fidelity" not in yy
    assert (oo["model"], oo["size"], oo["quality"]) == (
        "gpt-image-2",
        "1024x1024",
        "high",
    )
    assert transport.calls[2]["headers"]["Authorization"] == "Bearer oo-key"
    assert result.raw_usage["network_requests"] == 3


def test_non_single_dispatch_also_skips_unreachable_accounts(tmp_path: Path) -> None:
    transport = Script(**{"image-primary": [_not_dispatched()]})
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    result = asyncio.run(gateway.edit(_request(single_dispatch=False)))
    assert result.outcome == ProviderOutcome.SUCCEEDED
    assert transport.urls == [PRIMARY, YY]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"error": {"message": "Bad gateway"}},
        {"error": {"message": "upstream unavailable"}},
    ],
)
def test_single_dispatch_bare_502_stays_unknown_and_is_not_resent(
    tmp_path: Path, payload: Any
) -> None:
    """A bare 502 may hide a job the upstream already took: never resend it."""
    transport = Script(**{"image-primary": [(502, payload)]})
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    result = asyncio.run(gateway.edit(_request()))
    assert transport.urls == [PRIMARY]
    assert result.outcome == ProviderOutcome.OUTCOME_UNKNOWN


# -- all routes fail ------------------------------------------------------


def test_every_account_refusing_is_a_retryable_failure_not_unknown(
    tmp_path: Path,
) -> None:
    transport = Script(
        **{
            "image-primary": [(503, OVERLOADED)],
            "yy": [(503, NO_ACCOUNTS)],
            "oo": [(503, {})],
        }
    )
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    result = asyncio.run(gateway.edit(_request()))
    assert transport.urls == [PRIMARY, YY, OO]
    assert result.outcome == ProviderOutcome.FAILED
    assert result.error_code == "IMAGE_REQUEST_FAILED"
    assert result.retryable is True and result.http_status == 503
    assert result.artifact is None


def test_last_account_rate_limited_reports_rate_limit(tmp_path: Path) -> None:
    transport = Script(
        **{
            "image-primary": [(503, OVERLOADED)],
            "yy": [(503, OVERLOADED)],
            "oo": [(429, {"error": {"message": "slow down"}})],
        }
    )
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    result = asyncio.run(gateway.edit(_request()))
    assert result.outcome == ProviderOutcome.FAILED
    assert result.error_code == "IMAGE_RATE_LIMITED" and result.retryable is True


def test_every_account_unreachable_is_failed_without_dispatch(tmp_path: Path) -> None:
    transport = Script(
        **{
            "image-primary": [_not_dispatched()],
            "yy": [_not_dispatched()],
            "oo": [_not_dispatched()],
        }
    )
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    result = asyncio.run(gateway.edit(_request()))
    assert len(transport.calls) == 3
    assert result.outcome == ProviderOutcome.FAILED
    assert result.error_code == "PROVIDER_TRANSPORT_FAILED"
    assert result.retryable is True
    assert result.raw_usage["network_requests"] == 0


def test_single_route_unknown_behaviour_is_unchanged() -> None:
    transport = Script(**{"image-primary": [(504, {})]})
    gateway = _gateway(transport, _settings())
    result = asyncio.run(gateway.edit(_request()))
    assert transport.urls == [PRIMARY]
    assert result.outcome == ProviderOutcome.OUTCOME_UNKNOWN


# -- health and preference ----------------------------------------------


def test_refusing_account_is_parked_behind_healthy_ones(tmp_path: Path) -> None:
    transport = Script(
        **{"image-primary": [(503, OVERLOADED), (503, OVERLOADED), "ok"]}
    )
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    for _ in range(2):
        assert (
            asyncio.run(gateway.edit(_request())).outcome == ProviderOutcome.SUCCEEDED
        )
    assert gateway.image_route_names() == ("yy", "ooapi", "primary")
    transport.calls.clear()
    asyncio.run(gateway.edit(_request()))
    assert transport.urls == [YY]
    # A parked account is still the last resort, never dropped.
    gateway.image_route_breaker.reset()
    assert gateway.image_route_names() == ("primary", "yy", "ooapi")


def test_preferred_route_goes_first_then_the_rest(tmp_path: Path) -> None:
    transport = Script(**{"oo": [(503, OVERLOADED)]})
    gateway = _gateway(
        transport, _settings(image_failover_routes=_routes_json(tmp_path))
    )
    result = asyncio.run(gateway.edit(_request(image_route="ooapi")))
    assert result.outcome == ProviderOutcome.SUCCEEDED
    assert transport.urls == [OO, PRIMARY]
    transport.calls.clear()
    asyncio.run(gateway.edit(_request(image_route="image-failover")))  # stale grant
    assert transport.urls == [PRIMARY]


# -- configuration ------------------------------------------------------


def _bad(**changes: object) -> str:
    route: dict[str, object] = {
        "name": "yy",
        "base_url": "https://a.example",
        "api_key_file": "/k",
        "model": "m",
    }
    route.update(changes)
    return json.dumps([route])


@pytest.mark.parametrize(
    "raw",
    [
        "{not json",
        '{"name": "yy"}',
        _bad(name="primary"),
        _bad(base_url="ftp://a"),
        _bad(api_key_file="k"),
        _bad(concurrency=0),
        _bad(omit_fields=["size"]),
        _bad(api_key="inline-secrets-are-not-accepted"),
        json.dumps(
            [json.loads(_bad())[0], json.loads(_bad(base_url="https://b.example"))[0]]
        ),
    ],
)
def test_malformed_configuration_is_rejected_at_startup(raw: str) -> None:
    with pytest.raises(ValueError):
        _settings(image_failover_routes=raw)


def test_environment_variable_and_missing_key_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    routes = json.loads(_routes_json(tmp_path))
    routes[0]["api_key_file"] = str(tmp_path / "missing.key")
    monkeypatch.setenv("POLARIS_IMAGE_FAILOVER_ROUTES", json.dumps(routes))
    settings = Settings(
        _env_file=None,
        image_api_key="image-primary-key",
        image_base_url="https://image-primary.example",
    )
    assert [
        r["name"] for r in parse_image_failover_routes(settings.image_failover_routes)
    ] == [
        "yy",
        "ooapi",
    ]
    gateway = build_tengli_gateway(settings)
    assert gateway.image_route_names() == ("primary", "ooapi")
    assert "image failover route yy skipped" in caplog.text
    assert "yy-key" not in caplog.text


def test_not_accepted_classifier_keeps_outputs_and_unknowns_out() -> None:
    assert (
        _image_not_accepted(503, {"error": {"message": "x"}, "data": [{"url": "u"}]})
        is False
    )
    assert _image_not_accepted(504, {"error": {"message": "upstream timeout"}}) is False
    assert _image_not_accepted(200, {}) is False
    assert _image_not_accepted(503, None) is True


# -- global admission --------------------------------------------------


def test_global_image_concurrency_of_50_admits_exactly_50(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLARIS_IMAGE_GLOBAL_CONCURRENCY", "50")
    settings = Settings(
        _env_file=None,
        image_api_key="image-primary-key",
        image_base_url="https://image-primary.example",
        task_runner="tengli",
    )
    assert settings.image_global_concurrency == 50
    active = peak = 0

    class Slow(Script):
        async def post_multipart(self, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.6)
            active -= 1
            return await super().post_multipart(**kwargs)

    gateway = build_tengli_gateway(settings)
    gateway.transport = Slow()

    async def burst() -> list[Any]:
        return await asyncio.gather(
            *(
                gateway.edit(
                    _request(idempotency_key=f"idem-{i}", single_dispatch=False)
                )
                for i in range(60)
            )
        )

    results = asyncio.run(burst())
    assert all(r.outcome == ProviderOutcome.SUCCEEDED for r in results)
    assert peak == 50


def test_full_failover_account_hands_the_job_to_the_next_one(
    tmp_path: Path, _fake_redis: Any
) -> None:
    import time

    transport = Script(**{"image-primary": [(503, OVERLOADED)]})
    gateway = _gateway(
        transport,
        _settings(task_runner="tengli", image_failover_routes=_routes_json(tmp_path)),
    )
    yy = gateway._image_route_queues["yy"]
    _fake_redis.zadd(yy.key, {f"busy-{i}": time.time() + 600 for i in range(yy.limit)})
    result = asyncio.run(gateway.edit(_request()))
    assert result.outcome == ProviderOutcome.SUCCEEDED
    assert transport.urls == [PRIMARY, OO]
    attempts = result.raw_usage["metrics"]["provider_attempts"]
    assert [(a["route"], a.get("request_dispatched", True)) for a in attempts] == [
        ("primary", True),
        ("yy", False),
        ("ooapi", True),
    ]
    assert result.raw_usage["network_requests"] == 2
    # Busy is a local condition: it never parks the account.
    assert not gateway.image_route_breaker.is_open(gateway._edit_image_routes()[1])
