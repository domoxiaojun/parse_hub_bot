"""Regression tests for the interactive Bot adapter around the shared delivery core."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from parsehub.types import ImageParseResult, MusicFile, MusicParseResult
from pyrogram import types
from pyrogram.errors import MediaInvalid

from ext import hooks
from ext.bot.sender import MessageSender, deliver, envelope_for, send_cached, send_media, send_raw, send_zip
from ext.cache import CacheEntry, persistent_cache
from ext.delivery.models import DeliveryError, MediaAsset, SendResult, plan
from ext.delivery.transport import TelegramTransport
from plugins.parse import guest
from repo.settings import SettingsConfig
from services.media import ProcessedMedia
from services.pipeline import PipelineResult


class Reporter:
    def __init__(self) -> None:
        self.errors: list[tuple[str, Exception]] = []
        self.dismissed = 0

    async def report_error(self, stage: str, error: Exception) -> None:
        self.errors.append((stage, error))

    async def dismiss(self) -> None:
        self.dismissed += 1


def sender() -> MessageSender:
    message = SimpleNamespace(
        chat=SimpleNamespace(id=123),
        message_thread_id=None,
        id=456,
    )
    return MessageSender(SimpleNamespace(), message, SettingsConfig())


def parse_result() -> SimpleNamespace:
    return SimpleNamespace(raw_url="https://example.com/post", title="标题", content="正文")


def test_custom_content_is_appended_to_parsed_body() -> None:
    envelope = envelope_for(sender(), parse_result(), (), "附加说明")
    assert envelope.body == "正文\n\n附加说明"


def test_raw_delivery_failure_reports_error_and_cleans(monkeypatch) -> None:
    async def run() -> None:
        reporter = Reporter()
        result = PipelineResult(parse_result())
        failure = DeliveryError("upload_failed")
        monkeypatch.setattr("ext.bot.sender.send_content", AsyncMock(side_effect=failure))
        assert await send_raw(sender(), result, reporter, _t=lambda value: value) is False
        assert reporter.errors == [("上传", failure)]

    asyncio.run(run())


def test_zip_pack_failure_reports_error(monkeypatch, tmp_path: Path) -> None:
    async def run() -> None:
        reporter = Reporter()
        output = tmp_path / "output"
        output.mkdir()
        result = PipelineResult(parse_result(), output_dir=output)
        failure = OSError("disk full")
        monkeypatch.setattr("ext.bot.sender.pack_dir_to_tar_gz", lambda *_: (_ for _ in ()).throw(failure))
        assert await send_zip(sender(), result, reporter, _t=lambda value: value) is False
        assert reporter.errors == [("上传", failure)]

    asyncio.run(run())


def test_chat_gallery_uses_current_settings_on_cache_hits(monkeypatch) -> None:
    chat = sender()
    chat.config.rich_media_mode = True
    parsed = ImageParseResult(title="画册", photo=["one", "two"])
    parsed.raw_url = "https://jandan.net/t/123"
    assets = tuple(MediaAsset(ref, "photo", ref) for ref in ("one", "two"))
    refs = [{"key": a.key, "refs": {"media": a.media}, "representation": "preview"} for a in assets]
    capture = AsyncMock(return_value=SendResult("rich", "sent", assets_cached=refs))
    monkeypatch.setattr("ext.bot.sender.send_content", capture)
    monkeypatch.setattr("ext.bot.sender.pipeline_assets_async", AsyncMock(return_value=assets))
    entry = asyncio.run(send_media(chat, parsed, [], _t=lambda v: v))
    assert entry and entry.rich_media is True

    def render():
        envelope = capture.await_args.args[1]
        batch, = plan(envelope)
        client = SimpleNamespace(send_rich_message=AsyncMock())
        uploaded = [SimpleNamespace(asset=a, refs={"media": a.media}) for a in batch.assets]
        asyncio.run(TelegramTransport(client, "123").rich(envelope.dest, [(batch, uploaded)]))
        return client.send_rich_message.await_args.kwargs["rich_message"].blocks[0]

    assert isinstance(render(), types.InputRichBlockSlideshow)
    legacy = CacheEntry.model_validate(entry.model_dump(exclude={"rich_media"}))
    chat.config.rich_slideshow = False
    asyncio.run(send_cached(chat, legacy, parsed.raw_url))
    collage = render()
    assert isinstance(collage, types.InputRichBlockCollage)
    assert [block.photo.media for block in collage.blocks] == ["one", "two"]
    chat.config.rich_media_mode = False
    asyncio.run(send_cached(chat, entry, parsed.raw_url))
    assert plan(capture.await_args.args[1])[0].kind == "album"


def test_large_gallery_keeps_every_cover_and_captions_only_last_batch() -> None:
    chat = sender()
    chat.config.rich_media_mode = True
    assets = tuple(MediaAsset(str(i), "live_photo", f"video{i}", f"photo{i}") for i in range(26))
    envelope = envelope_for(chat, parse_result(), assets, rich_media=True)
    batches = plan(envelope)
    assert [len(b.assets) for b in batches] == [25, 1]
    client = SimpleNamespace(send_rich_message=AsyncMock())
    transport = TelegramTransport(client, "123")
    for batch in batches:
        refs = [SimpleNamespace(asset=a, refs={"media": a.media, "photo": a.photo}) for a in batch.assets]
        asyncio.run(transport.rich(envelope.dest, [(batch, refs)]))
    first, last = [call.kwargs["rich_message"].blocks for call in client.send_rich_message.await_args_list]
    assert len(first) == 1 and len(first[0].blocks) == 25
    assert last[0].video.video_cover == "photo25" and isinstance(last[-1], types.InputRichBlockFooter)


@pytest.mark.parametrize("error,retry", [(MediaInvalid(), True), (TimeoutError(), False)])
def test_gallery_falls_back_only_after_definite_rejection(monkeypatch, error, retry) -> None:
    chat = sender()
    chat.config.rich_media_mode = True
    asset = MediaAsset("photo", "photo", "file")
    envelope = envelope_for(chat, parse_result(), (asset,), rich_media=True)
    upload = SimpleNamespace(asset=asset, refs={"media": "file"}, representation="native")
    transport = SimpleNamespace(upload=AsyncMock(return_value=upload), rich=AsyncMock(side_effect=error),
                                native=AsyncMock(return_value=[SimpleNamespace(id=123)]), remember=lambda *_: None)
    monkeypatch.setattr("ext.bot.sender.TelegramTransport", lambda *_: transport)
    if retry:
        assert asyncio.run(deliver(chat.cli, envelope, "test")).status == "sent"
        transport.native.assert_awaited_once()
    else:
        with pytest.raises(DeliveryError, match="delivery_unknown"):
            asyncio.run(deliver(chat.cli, envelope, "test"))
        transport.native.assert_not_awaited()


def test_guest_reuses_live_cache_and_renders_prepared_music(tmp_path: Path) -> None:
    hooks.install(bot=True)
    assert guest.persistent_cache is persistent_cache
    entry = CacheEntry.model_validate({"parse_result": {"title": "Live"}, "media": [
        {"type": "live_photo", "file_id": "cover", "video_file_id": "motion"},
    ]})
    url = "https://jandan.net/t/123"
    article = guest._cached_rich_result(entry, url, SettingsConfig())
    video = article.input_message_content.rich_message.blocks[0].video
    assert (video.media, video.video_cover) == ("motion", "cover")

    file = tmp_path / "music.m4a"
    file.write_bytes(b"audio")
    parsed = MusicParseResult(title="音乐", music="audio")
    parsed.raw_url = url
    result = PipelineResult(parsed, [ProcessedMedia(MusicFile(path=file, duration=7))])
    article = asyncio.run(guest._to_guest_rich(result, SettingsConfig()))
    audio = article.input_message_content.rich_message.blocks[0].audio
    assert audio.media == str(file) and audio.duration == 7
