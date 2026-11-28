"""Offline coverage for the Bot and Worker adapter to ParseHub 2.4.4."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from parsehub.errors import (
    ContentUnavailableFallbackError,
    FallbackAttempt,
    InvalidUrlError,
    LoginRequiredError,
    ParseError,
    UnsupportedError,
)
from parsehub.types import ImageParseResult
from parsehub.utils.helpers import SecretCookie
from pydantic import SecretStr

from ext import hooks
from ext.worker.engine import ParseHubEngine
from services import ParseService
from services.cookie_health import CookieHealth


def test_worker_advertises_and_recognizes_new_domains(tmp_path: Path) -> None:
    hooks.install()
    engine = ParseHubEngine(tmp_path, ParseService())
    platforms = {p["id"]: p for p in engine.capabilities()["platforms"]}
    for platform, domain, url in (
        ("jandan", "jandan.net", "https://jandan.net/p/12345"),
        ("bilibili", "bilibili.tv", "https://www.bilibili.tv/en/video/12345"),
    ):
        assert domain in platforms[platform]["domains"]
        assert engine.identify(url) == platform


@pytest.mark.parametrize(("error", "credential", "code"), [
    (LoginRequiredError(), False, "credentials_required"),
    (LoginRequiredError(), True, "credentials_invalid"),
    (InvalidUrlError(), False, "unsupported_url"),
    (UnsupportedError(), True, "unsupported_url"),
])
def test_specific_error_inside_final_fallback(error: ParseError, credential: bool, code: str) -> None:
    wrapped = ContentUnavailableFallbackError([
        FallbackAttempt("first", UnsupportedError()), FallbackAttempt("last", error),
    ])
    failure = ParseHubEngine._log_failure("parse", "bilibili", wrapped, credential)
    assert ParseHubEngine._failure_code(failure, credential) == code


def test_normal_parse_updates_cookie_health_after_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    from core import pl_cfg

    hooks.install()
    service = ParseService()
    health = CookieHealth()
    cookie = "session=offline"
    url = "https://www.bilibili.com/video/BV1234567890"
    monkeypatch.setattr("services.parser.cookie_health", health)
    monkeypatch.setattr(type(pl_cfg), "roll_cookie", lambda *_: SecretStr(cookie))
    failed = ImageParseResult()
    failed.fallback_errors = [FallbackAttempt("cookie", ParseError(cookie=SecretCookie(cookie)))]
    monkeypatch.setattr(service.parser, "parse", AsyncMock(side_effect=[failed, ImageParseResult()]))
    asyncio.run(service.parse(url))
    stat = health.get(cookie)
    assert stat and stat.fail_streak == 1 and health.last_failed_url("bilibili") == url
    asyncio.run(service.parse(url))
    assert stat.fail_streak == 0 and stat.last_success_at is not None
