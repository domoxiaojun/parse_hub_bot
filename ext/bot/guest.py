"""Adapt guest replies to the same prepared media and cache entries as ordinary chats."""

from collections.abc import Iterable

from parsehub.types import LivePhotoFile, MusicFile
from pyrogram.types import InputRichBlock

from ext.cache import CacheMedia
from ext.delivery.assets import cached_assets, pipeline_assets_async
from ext.delivery.models import MediaAsset
from ext.delivery.rich import media_block
from plugins.parse.rich import build_rich_media_blocks
from services import PipelineResult


def _blocks(assets: Iterable[MediaAsset]) -> list[InputRichBlock]:
    return [media_block(asset, str(asset.media), str(asset.photo) if asset.photo else None) for asset in assets]


def cached_blocks(media: list[CacheMedia]) -> list[InputRichBlock]:
    return _blocks(cached_assets(media))


async def prepared_blocks(
    result: PipelineResult, *, video_cover: bool, skip_gifs: bool = False,
) -> list[InputRichBlock]:
    if not any(isinstance(item.source, (LivePhotoFile, MusicFile)) for item in result.processed_list):
        return await build_rich_media_blocks(result, video_cover=video_cover, skip_gifs=skip_gifs)
    assets = await pipeline_assets_async(result.processed_list, str(result.parse_result.raw_url))
    return _blocks(asset for asset in assets if not (skip_gifs and asset.type == "animation"))
