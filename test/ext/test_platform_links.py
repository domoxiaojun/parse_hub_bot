"""Public aliases must resolve to usable parser input, not merely match a domain."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from parsehub import ParseHub
from parsehub.errors import ParseError
from yt_dlp.extractor.facebook import FacebookIE
from yt_dlp.extractor.snapchat import SnapchatSpotlightIE

from ext.hooks import install_content_compat
from ext.platform_links import DOMAINS, advertised_patterns

# Include mobile/short subdomains as well as each advertised suffix.
EXAMPLES = [
    ("twitter", "https://twitter.com/example/status/123"),
    ("twitter", "https://x.com/example/status/123"),
    ("twitter", "https://fixupx.com/example/status/123"),
    ("twitter", "https://t.co/abc"),
    ("twitter", "https://mobile.twitter.com/example/status/123"),
    ("instagram", "https://www.instagram.com/reel/ABC123/"),
    ("instagram", "https://instagr.am/reel/ABC123/"),
    ("youtube", "https://www.youtube.com/watch?v=AbCdEfGh123"),
    ("youtube", "https://youtu.be/AbCdEfGh123"),
    ("youtube", "https://m.youtube.com/watch?v=AbCdEfGh123"),
    ("youtube", "https://music.youtube.com/watch?v=AbCdEfGh123"),
    ("facebook", "https://www.facebook.com/reel/123"),
    ("facebook", "https://fb.watch/abc"),
    ("facebook", "https://fb.com/reel/123"),
    ("facebook", "https://m.facebook.com/reel/123"),
    ("threads", "https://threads.com/@example/post/abc"),
    ("threads", "https://www.threads.net/@example/post/abc"),
    ("bilibili", "https://www.bilibili.com/video/BV1234567890"),
    ("bilibili", "https://www.bilibili.tv/en/video/12345"),
    ("bilibili", "https://b23.tv/abc"),
    ("bilibili", "https://bili2233.cn/abc"),
    ("douyin", "https://www.douyin.com/video/12345"),
    ("douyin", "https://v.douyin.com/l006R0DVoaU/"),
    ("douyin", "https://www.iesdouyin.com/share/video/12345"),
    ("tiktok", "https://www.tiktok.com/@abc/video/12345"),
    ("tiktok", "https://vm.tiktok.com/Zabc123/"),
    ("tiktok", "https://vt.tiktok.com/Zabc123/"),
    ("weibo", "https://weibo.com/123/abcd"),
    ("weibo", "https://weibo.cn/123/abcd"),
    ("weibo", "https://m.weibo.cn/detail/123456"),
    ("xhs", "https://www.xiaohongshu.com/explore/abc123"),
    ("xhs", "https://xhslink.com/a/abc123"),
    ("xhs", "https://xhslink.cn/a/abc123"),
    ("xhs", "https://r.rednote.com/o/8aAOBhgoJU5"),
    ("xhs", "https://www.rednote.cn/discovery/item/abc123"),
    ("tieba", "https://tieba.baidu.com/p/123456"),
    ("weixin", "https://mp.weixin.qq.com/s/abc"),
    ("weixin_channels", "https://weixin.qq.com/sph/abc"),
    ("kuaishou", "https://www.kuaishou.com/short-video/abc"),
    ("kuaishou", "https://gifshow.com/abc"),
    ("kuaishou", "https://v.chenzhongtech.com/abc"),
    ("kuaishou", "https://v.kuaishou.com/abc"),
    ("coolapk", "https://www.coolapk.com/feed/12345"),
    ("pipix", "https://h5.pipix.com/s/abc"),
    ("zuiyou", "https://share.xiaochuankeji.cn/hybrid/share/post?pid=12345"),
    ("zuiyou", "https://s.izuiyou.com/s/abc"),
    ("xiaoheihe", "https://www.xiaoheihe.cn/app/bbs/link/12345"),
    ("snapchat", "https://www.snapchat.com/@example/spotlight/abcd"),
    ("snapchat", "https://t.snapchat.com/abc"),
    ("zhihu", "https://www.zhihu.com/question/123456"),
    ("zhihu", "https://zhuanlan.zhihu.com/p/12345"),
    ("douban", "https://www.douban.com/group/topic/123456/"),
    ("douban", "https://douc.cc/abc"),
    ("bangumi", "https://bgm.tv/blog/123456"),
    ("bangumi", "https://bangumi.tv/blog/123456"),
    ("bangumi", "https://chii.in/blog/123456"),
    ("medium", "https://medium.com/@example/article-123456789abc"),
    ("toutiao", "https://www.toutiao.com/article/123456/"),
    ("jandan", "https://jandan.net/t/12345"),
]


def test_registered_link_contract() -> None:
    install_content_compat()
    parser = ParseHub()
    assert {p["id"] for p in parser.get_platforms()} == set(DOMAINS)
    covered: set[tuple[str, str]] = set()
    for platform, url in EXAMPLES:
        detected = parser.get_platform(url)
        assert detected and detected.id == platform, url
        host = urlsplit(url).hostname or ""
        covered.update((platform, d) for d in DOMAINS[platform] if host == d or host.endswith("." + d))
    assert covered == {(platform, d) for platform, domains in DOMAINS.items() for d in domains}
    # Explicit opt-in: ordinary Worker tests never search neighbouring checkouts.
    if snapshot := os.environ.get("MIDOBAN_PARSEHUB_DOMAINS"):
        assert json.loads(Path(snapshot).read_text()) == {key: list(value) for key, value in DOMAINS.items()}


@pytest.mark.parametrize(
    "platform,source,canonical",
    [
        ("instagram", "instagr.am/reel/ABC123/", "www.instagram.com/reel/ABC123/"),
        ("instagram", "www.instagr.am/p/ABC123/", "www.instagram.com/p/ABC123/"),
        ("facebook", "fb.com/reel/123", "www.facebook.com/reel/123"),
        ("facebook", "www.fb.com/watch?v=123&tracking=z", "www.facebook.com/watch?v=123"),
        ("douyin", "www.iesdouyin.com/share/video/123/?x=1", "www.douyin.com/video/123"),
        ("douyin", "iesdouyin.com/share/note/123/", "www.douyin.com/note/123"),
        ("kuaishou", "gifshow.com/short-video/abc", "www.kuaishou.com/short-video/abc"),
    ],
)
def test_content_aliases(platform: str, source: str, canonical: str) -> None:
    install_content_compat()
    parser = ParseHub()
    url = "https://" + source
    detected = parser.get_platform(url)
    assert detected and detected.id == platform
    normalized = asyncio.run(parser.get_raw_url(url))
    assert normalized == "https://" + canonical
    assert parser.get_platform(normalized) == detected


@pytest.mark.parametrize(
    "platform,short,target",
    [
        ("facebook", "fb.watch/abc/", "www.facebook.com/watch?v=123"),
        ("facebook", "fb.watch/abc/", "www.facebook.com/watch/?v=123"),
        ("snapchat", "t.snapchat.com/abc", "www.snapchat.com/spotlight/ABC"),
        ("kuaishou", "gifshow.com/abc", "gifshow.com/short-video/abc"),
        ("snapchat", "t.snapchat.com/abc", "www.snapchat.com/@user/spotlight/ABC"),
        ("kuaishou", "gifshow.com/abc", "www.kuaishou.com/short-video/abc"),
    ],
)
def test_short_url_resolution(monkeypatch: Any, platform: str, short: str, target: str) -> None:
    install_content_compat()
    parser = ParseHub()
    url = "https://" + short
    detected = parser.get_platform(url)
    assert detected and detected.id == platform
    assert len(advertised_patterns(platform, "upstream")) > 1
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        assert "authorization" not in request.headers and "cookie" not in request.headers
        if len(calls) == 1:
            return httpx.Response(302, headers={"location": "/next"})
        return httpx.Response(302, headers={"location": "https://" + target})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(**kw, transport=httpx.MockTransport(handler)))
    result = asyncio.run(parser.get_raw_url(url))
    if platform == "facebook":
        assert result == "https://www.facebook.com/watch?v=123" and FacebookIE.suitable(result)
    elif platform == "snapchat":
        assert result == "https://www.snapchat.com/spotlight/ABC" and SnapchatSpotlightIE.suitable(result)
    else:
        assert result == "https://www.kuaishou.com/short-video/abc"
    assert calls == [url, str(httpx.URL(url).join("/next"))]


@pytest.mark.parametrize(
    "destination",
    [
        "https://www.facebook.com.evil.invalid/reel/123",
        "https://x.com/user/status/123",
        "https://www.facebook.com:8443/reel/123",
        "https://user@www.facebook.com/reel/123",
        "https://www.facebook.com/login/",
        "https://fb.watch/abc",
        "",
    ],
)
def test_short_url_rejects_invalid_destination(monkeypatch: Any, destination: str) -> None:
    install_content_compat()
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if destination:
            return httpx.Response(302, headers={"location": destination})
        return httpx.Response(200)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(**kw, transport=httpx.MockTransport(handler)))
    with pytest.raises(ParseError):
        asyncio.run(ParseHub().get_raw_url("https://fb.watch/abc"))
    assert calls == ["https://fb.watch/abc"]


@pytest.mark.parametrize(
    "source",
    [
        "instagr.am.evil.invalid/p/ABC",
        "fb.com/profile/123",
        "iesdouyin.com/share/user/123",
        "gifshow.com/user/abc",
        "t.snapchat.com/",
        "fb.watch/",
        "another.fb.watch/abc",
    ],
)
def test_alias_must_be_a_supported_content_link(source: str) -> None:
    install_content_compat()
    assert ParseHub().get_platform("https://" + source) is None
