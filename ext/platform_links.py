"""Structured host checks and explicit legacy entry points for registered providers."""

import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from parsehub.errors import ParseError

DOMAINS = {
    "weixin": ("mp.weixin.qq.com",),
    "twitter": ("x.com", "twitter.com", "fixupx.com", "t.co"),
    "youtube": ("youtube.com", "youtu.be"),
    "bilibili": ("bilibili.com", "bilibili.tv", "b23.tv", "bili2233.cn"),
    "douyin": ("douyin.com", "iesdouyin.com"),
    "tiktok": ("tiktok.com",),
    "instagram": ("instagram.com", "instagr.am"),
    "threads": ("threads.com", "threads.net"),
    "weibo": ("weibo.com", "weibo.cn"),
    "zhihu": ("zhihu.com",),
    "xhs": ("xiaohongshu.com", "xhslink.com", "xhslink.cn", "rednote.com", "rednote.cn"),
    "kuaishou": ("kuaishou.com", "chenzhongtech.com", "gifshow.com"),
    "facebook": ("facebook.com", "fb.com", "fb.watch"),
    "snapchat": ("snapchat.com",),
    "coolapk": ("coolapk.com",),
    "tieba": ("tieba.baidu.com",),
    "douban": ("douban.com", "douc.cc"),
    "xiaoheihe": ("xiaoheihe.cn",),
    "pipix": ("pipix.com",),
    "zuiyou": ("xiaochuankeji.cn", "izuiyou.com"),
    "bangumi": ("bgm.tv", "bangumi.tv", "chii.in"),
    "medium": ("medium.com",),
    "toutiao": ("toutiao.com",),
    "weixin_channels": ("weixin.qq.com",),
    "jandan": ("jandan.net",),
}

# A content alias keeps the upstream post ID. Opaque short codes are different:
# only the platform itself can resolve them to a content URL.
_ALIASES = {
    "threads.net": ("threads", r"/(?:@[\w.]+/post|share)/.+", "www.threads.com"),
    "instagr.am": ("instagram", r"/(?:p|reel|reels)/[\w-]+/?", "www.instagram.com"),
    "fb.com": ("facebook", r"/(?:watch/?|reel/[\w-]+/?|share/[vr]/[\w-]+/?|[\w.-]+/videos/\d+/?)", "www.facebook.com"),
    "iesdouyin.com": ("douyin", r"/share/(?:video|note)/\d+/?", "www.douyin.com"),
    "gifshow.com": ("kuaishou", r"/short-video/[\w-]+/?", "www.kuaishou.com"),
}
_SHORT_HOSTS = {"twitter": "t.co", "facebook": "fb.watch", "snapchat": "t.snapchat.com", "kuaishou": "gifshow.com"}
_SHORT_PATH = r"/[\w-]+/?"


def valid_host(url: str, platform: str) -> bool:
    try:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        if any(host.endswith("." + domain) and host != "www." + domain for domain in _ALIASES):
            return False
        return (
            p.scheme in {"http", "https"}
            and p.username is None
            and p.password is None
            and p.port in {None, 80, 443}
            and any(host == d or host.endswith("." + d) for d in DOMAINS.get(platform, ()))
        )
    except ValueError:
        return False


def normalize(url: str) -> str:
    p = urlsplit(url)
    host = (p.hostname or "").removeprefix("www.")
    if host in {"facebook.com", "m.facebook.com"} and p.path.rstrip("/") == "/watch":
        return p._replace(netloc="www.facebook.com", path="/watch").geturl()
    if host == "snapchat.com":
        if match := re.fullmatch(r"/@[\w.-]+/spotlight/([\w-]+)/?", p.path):
            return p._replace(path="/spotlight/" + match[1]).geturl()
    if host not in _ALIASES:
        return url
    _, path_pattern, target = _ALIASES[host]
    if not re.fullmatch(path_pattern, p.path):
        return ""
    path = p.path
    if host == "iesdouyin.com":
        path = path.removeprefix("/share").rstrip("/")
    elif host == "fb.com" and path.rstrip("/") == "/watch":
        path = "/watch"
    return p._replace(scheme="https", netloc=target, path=path).geturl()


def is_short_link(url: str) -> bool:
    p = urlsplit(url)
    return p.hostname in _SHORT_HOSTS.values() and bool(re.fullmatch(_SHORT_PATH, p.path))


def extra_match(url: str, platform: str) -> bool:
    p = urlsplit(url)
    if platform == "weixin":
        return p.path == "/s" and bool(p.query)
    if platform == "snapchat" and p.hostname in {"snapchat.com", "www.snapchat.com"}:
        return bool(re.fullmatch(r"/spotlight/[\w-]+/?", p.path))
    if platform in _SHORT_HOSTS:
        return p.hostname == _SHORT_HOSTS[platform] and is_short_link(url)
    if platform == "youtube":
        return p.path.startswith("/live/") and bool(p.path.removeprefix("/live/"))
    return False


def advertised_patterns(platform: str, original: str) -> list[str]:
    patterns = [original]
    if platform == "weixin":
        patterns.append(r"https?://mp\.weixin\.qq\.com/s\?.+")
    elif platform == "youtube":
        patterns.append(r"https?://(?:www\.|m\.)?youtube\.com/live/[^/?#]+(?:[?#].*)?")
    elif platform == "snapchat":
        patterns.append(r"https?://(?:www\.)?snapchat\.com/spotlight/[\w-]+/?(?:[?#].*)?$")
    elif platform == "facebook":
        patterns.append(r"https?://(?:www\.|m\.)?facebook\.com/watch/?\?v=.+")
    if platform in _SHORT_HOSTS:
        patterns.append(rf"https?://{re.escape(_SHORT_HOSTS[platform])}{_SHORT_PATH}(?:[?#].*)?$")
    for host, (provider, path, _) in _ALIASES.items():
        if provider == platform:
            patterns.append(rf"https?://(?:www\.)?{re.escape(host)}(?:{path})(?:[?#].*)?$")
    return patterns


async def _expand_short(parser: Any, platform: str, url: str) -> str:
    seen = set()
    async with httpx.AsyncClient(proxy=parser.proxy, timeout=30, follow_redirects=False) as client:
        for _ in range(10):
            if not valid_host(url, platform) or url in seen:
                break
            seen.add(url)
            if not is_short_link(url):
                target = normalize(url)
                if platform == "twitter" and not re.search(
                    r"(?:/status/|^/i/article/)\d+(?:/|$)", urlsplit(target).path
                ):
                    break
                if target and parser.match(target):
                    return target
                break
            if not extra_match(url, platform):
                break
            # Only read response headers; never request the landing page here.
            client.cookies.clear()
            async with client.stream("GET", url) as response:
                if not response.has_redirect_location:
                    break
                url = urljoin(url, response.headers["location"])
    raise ParseError("未获得可解析的同平台内容链接")


def content_url_handler(original: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[str]]:
    async def get_raw_url(self: Any, url: str, **kwargs: Any) -> str:
        platform = self.__platform__.id
        if platform in _SHORT_HOSTS and is_short_link(url):
            url = await _expand_short(self, platform, url)
        return await original(self, normalize(url), **kwargs)

    return get_raw_url
