"""Reproduce Instagram integration observations with synthetic data and no network."""

import asyncio
import copy
import importlib.metadata
import json
import os
import tempfile
from dataclasses import fields
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import yt_dlp
from parsehub.errors import DownloadError, ParseError
from parsehub.parsers.base.ytdlp import YtParser
from parsehub.parsers.parser.instagram import InstagramParser
from parsehub.provider_api.instagram import (
    InstagramAPI,
    InstagramMedia,
    InstagramPost,
    InstagramRestrictedError,
)
from parsehub.types import ImageRef
from parsehub.utils.helpers import SecretCookie
from yt_dlp.extractor.instagram import InstagramIE

OUT = Path(__file__).resolve().parent


def item(kind: int = 2, *, missing_video: bool = False) -> dict[str, Any]:
    return {
        "pk": "12345", "code": "fixture", "media_type": kind,
        "original_width": 1920, "original_height": 1080, "video_duration": 5,
        "image_versions2": {"candidates": [
            {"url": "https://cdn.example/low.jpg", "width": 640, "height": 360},
            {"url": "https://cdn.example/high.jpg", "width": 1920, "height": 1080},
        ]},
        "video_versions": [] if missing_video or kind == 1 else [
            {"type": 101, "url": "https://cdn.example/low.mp4", "width": 640, "height": 360},
            {"type": 102, "url": "https://cdn.example/high.mp4", "width": 1920, "height": 1080},
        ],
    }


def graph() -> dict[str, Any]:
    return {
        "__typename": "GraphVideo", "shortcode": "fixture", "id": "12345",
        "video_url": "https://cdn.example/embed.mp4", "video_duration": 5,
        "display_url": "https://cdn.example/low.jpg", "dimensions": {"width": 1920, "height": 1080},
        "display_resources": [
            {"src": "https://cdn.example/high.jpg", "config_width": 1920, "config_height": 1080},
        ],
    }


async def main() -> None:
    observations: dict[str, Any] = {}
    original = item()
    post = InstagramPost.from_v1(copy.deepcopy(original))
    media = post.media[0]
    assert media.video_url.endswith("low.mp4") and media.display_url.endswith("low.jpg")
    assert (media.width, media.height) == (1920, 1080)
    observations["candidate_selection"] = {
        "video_selected": "640x360 first candidate", "image_selected": "640x360 first candidate",
        "reported_dimensions": [media.width, media.height],
        "actual_selected_candidate_dimensions": [640, 360],
        "retained_fields": [f.name for f in fields(InstagramMedia)],
    }
    graph_media = InstagramPost.from_graph(graph()).media[0]
    assert graph_media.display_url.endswith("low.jpg")
    observations["graph_image_candidates"] = "display_url retained; display_resources unused"

    # A carousel video with no direct URL loses its type before Embed recovery.
    missing = InstagramPost.from_v1({
        "code": "fixture", "media_type": 8, "carousel_media": [item(missing_video=True)],
    })
    embed = AsyncMock(return_value={
        "__typename": "GraphSidecar", "shortcode": "fixture",
        "edge_sidecar_to_children": {"edges": [{"node": graph()}]},
    })
    with patch.object(InstagramAPI, "_fetch_embed", embed):
        filled = await InstagramAPI()._fill_missing_video_fields(None, missing, "fixture")
    with patch.object(InstagramParser, "_parse", AsyncMock(return_value=filled)):
        result = await InstagramParser()._do_parse("https://www.instagram.com/p/fixture/")
    assert embed.await_count == 0 and isinstance(result.media[0], ImageRef)
    observations["missing_carousel_video"] = {"embed_attempts": 0, "output_type": "ImageRef"}

    # Healthy mixed carousels preserve ordering, but never enter yt-dlp selection.
    carousel = InstagramPost.from_v1({
        "code": "fixture", "media_type": 8, "carousel_media": [item(1), item()],
    })
    ytdlp = AsyncMock(side_effect=AssertionError("carousel should not invoke yt-dlp in current code"))
    with patch.object(InstagramParser, "_parse", AsyncMock(return_value=carousel)), patch(
        "parsehub.parsers.parser.instagram.InstagramYtParse._parse", ytdlp,
    ):
        result = await InstagramParser()._do_parse("https://www.instagram.com/p/fixture/")
    assert [type(m).__name__ for m in result.media] == ["ImageRef", "VideoRef"]
    observations["carousel"] = {"order_preserved": True, "ytdlp_attempts": ytdlp.await_count}

    cookie = SecretCookie({"sessionid": "synthetic-only"})
    parser = InstagramParser(cookie=cookie, proxy="http://proxy.invalid:8080")
    fetch = AsyncMock(return_value=post)
    with patch.object(InstagramParser, "_fetch", fetch):
        await parser._parse("fixture")
    assert len(fetch.call_args.args) == 1 and fetch.await_count == 1
    observations["configured_cookie_anonymous_success"] = {"fetch_attempts": 1, "cookie_used": False}

    generic = AsyncMock(side_effect=ParseError("synthetic anonymous failure"))
    with patch.object(InstagramParser, "_fetch", generic):
        try:
            await parser._parse("fixture")
        except ParseError:
            pass
        else:
            raise AssertionError("expected anonymous failure")
    assert generic.await_count == 1
    restricted = ParseError("synthetic restricted response")
    restricted.__cause__ = InstagramRestrictedError("synthetic restricted response")
    restricted_fetch = AsyncMock(side_effect=[restricted, post])
    with patch.object(InstagramParser, "_fetch", restricted_fetch):
        await parser._parse("fixture")
    assert restricted_fetch.await_count == 2 and restricted_fetch.call_args.args[1] is cookie
    observations["cookie_fallback"] = {"generic_error_attempts": 1, "restricted_error_attempts": 2}

    info = {
        "id": "12345", "title": "synthetic", "description": "", "duration": 5,
        "width": 1920, "height": 1080, "url": "https://cdn.example/ytdlp-high.mp4",
    }
    extractor = AsyncMock(return_value=info)
    with patch.object(InstagramParser, "_parse", AsyncMock(return_value=post)), patch(
        "parsehub.parsers.base.ytdlp._run_ytdlp_json", extractor,
    ):
        selected = await parser._do_parse("https://www.instagram.com/reel/fixture/")
    assert extractor.call_args.kwargs["cookie_text"] is None
    assert extractor.call_args.kwargs["proxy"] == parser.proxy
    observations["single_video"] = {
        "result_type": type(selected).__name__, "proxy_forwarded": True, "cookie_forwarded": False,
        "media_url": "provider low.mp4", "download_recipe_url": "yt-dlp ytdlp-high.mp4",
    }

    failing_download = AsyncMock(side_effect=RuntimeError("synthetic download failure"))
    direct_download = AsyncMock(side_effect=AssertionError("unexpected direct fallback"))
    with tempfile.TemporaryDirectory(prefix="instagram-audit-download-") as folder, patch(
        "parsehub.parsers.base.ytdlp._run_ytdlp_download", failing_download,
    ), patch("parsehub.types.result.download", direct_download):
        try:
            await selected._do_download(output_dir=Path(folder))
        except DownloadError:
            pass
        else:
            raise AssertionError("expected yt-dlp download failure")
    assert failing_download.await_count == 1 and direct_download.await_count == 0
    observations["download_failure"] = {"ytdlp_attempts": 1, "direct_fallback_attempts": 0}

    playlist = {"_type": "playlist", "entries": [
        {**info, "id": "first", "title": "first"}, {**info, "id": "second", "title": "second"},
    ]}
    with patch("parsehub.parsers.base.ytdlp._run_ytdlp_json", AsyncMock(return_value=playlist)):
        first = await YtParser()._parse("https://www.instagram.com/p/fixture/")
    assert first.info_json["id"] == "first"
    observations["generic_playlist_adapter"] = "keeps only first entry; cannot directly replace a carousel adapter"

    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        extracted = InstagramIE(ydl)._extract_product_media(original)
    assert len(extracted["formats"]) == 2
    observations["existing_ytdlp_capability"] = {
        "progressive_candidates_retained": len(extracted["formats"]),
        "candidate_dimensions": [[f["width"], f["height"]] for f in extracted["formats"]],
    }

    # Non-zero parser metadata prevents the downloaded file model from probing the file.
    from parsehub.types import VideoFile

    with patch("parsehub.types.media_file.MediaInfoReader.read", side_effect=AssertionError("unexpected probe")):
        file = VideoFile(path="synthetic-not-opened.mp4", width=1920, height=1080, duration=5)
    assert file.width == 1920
    observations["file_metadata"] = "non-zero width/duration are trusted; not a quality verification"

    report = {
        "parsehub": importlib.metadata.version("parsehub"), "yt_dlp": importlib.metadata.version("yt-dlp"),
        "synthetic_only": True, "observations": observations,
    }
    (OUT / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    asyncio.run(main())
