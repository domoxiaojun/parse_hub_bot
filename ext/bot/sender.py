"""Bot-side delivery adapter over the shared envelope core.

Upstream ``plugins.parse.sender`` still owns ``MessageSender`` (text, typing,
rich message helpers). The fork only replaces the media/document sending
functions so that the interactive Bot and the Worker share one send path.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from easy_ai18n import PreLocaleSelector
from parsehub.types import AnyParseResult
from pyrogram.errors import FloodWait, Forbidden, SlowmodeWait
from pyrogram.types import InputRichMessage, Message

from core import bs
from ext.bot.captions import build_caption_by_str
from ext.cache import CacheEntry, CacheParseResult
from ext.delivery.assets import cache_assets, cached_assets, pipeline_assets_async
from ext.delivery.models import DeliveryEnvelope, DeliveryError, Destination, MediaAsset, SendResult, asset_key_async
from ext.delivery.sender import send_envelope
from ext.delivery.transport import MemoryReferences, TelegramTransport
from log import logger
from plugins.parse.rich import is_rich_media_result
from plugins.parse.sender import MAX_RETRIES, MessageSender
from services import PipelineResult, StatusReporter
from services.media import ProcessedMedia
from utils.helpers import pack_dir_to_tar_gz, to_list

logger = logger.bind(name="ParseSender")
_background_tasks: set[asyncio.Task[Any]] = set()


def track_background(task: asyncio.Task[Any]) -> None:
    """Keep a strong reference and swallow the result so fire-and-forget tasks are never GC'd or left unretrieved."""
    _background_tasks.add(task)

    def done(t: asyncio.Task[Any]) -> None:
        _background_tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            logger.debug(f"后台任务失败: {type(t.exception()).__name__}: {t.exception()}")

    task.add_done_callback(done)


class SendFailed(RuntimeError):
    """Raised after retries; ``__cause__`` carries the last Telegram error."""


class ForkMessageSender(MessageSender):
    """Upstream sender whose failures keep their cause, so callers can still detect ``Forbidden``."""

    def _delete_later(self, sent: Message | Sequence[Message]) -> None:
        if self.delete_after_seconds is None:
            return

        messages = to_list(sent)

        async def fn() -> None:
            await asyncio.sleep(self.delete_after_seconds or 0)
            for message in messages:
                try:
                    await message.delete()
                except Exception as e:
                    logger.debug(
                        f"定时删除消息失败: chat_id={message.chat and message.chat.id}, msg_id={message.id}, error={e}"
                    )

        track_background(asyncio.get_running_loop().create_task(fn()))

    @staticmethod
    async def _send[T](send_coro_fn: Callable[[], Awaitable[T]]) -> T:
        for attempt in range(MAX_RETRIES):
            try:
                return await send_coro_fn()
            except (FloodWait, SlowmodeWait) as e:
                if attempt < MAX_RETRIES - 1:
                    wait_seconds = e.seconds if e.seconds is not None else 0.5
                    logger.warning(f"{e.ID} 重试 ({attempt + 1}/{MAX_RETRIES})，等待 {wait_seconds}s")
                    await asyncio.sleep(float(wait_seconds))
                else:
                    raise
            except Forbidden as e:
                logger.warning(f"消息发送失败, Bot 无权限: {e}")
                raise SendFailed("消息发送失败") from e
            except Exception as e:
                logger.warning(f"消息发送失败: {type(e).__name__}: {e}")
                raise SendFailed("消息发送失败") from e
            await asyncio.sleep(0.5)
        raise SendFailed("消息发送失败")


async def deliver(cli: Any, envelope: DeliveryEnvelope, request_id: str) -> SendResult:
    """Deliver one Bot request without coupling it to the Worker journal or SQLite."""
    del request_id  # The interactive Bot has no process-restart recovery path.
    state: dict[str, Any] = {}
    transport = TelegramTransport(cli, bs.bot_token.split(":")[0], MemoryReferences())
    result = await send_envelope(envelope, transport, state, lambda: None)
    if result.status == "failed" and state.get("galleryRejected") and not result.message_ids:
        result = await send_envelope(replace(envelope, rich_slideshow=None), transport, {}, lambda: None)
    if result.status != "sent":
        raise DeliveryError("delivery_unknown" if result.status == "unknown" else "delivery_incomplete")
    return result


def envelope_for(
    sender: MessageSender,
    parse_result: Any,
    assets: tuple[MediaAsset, ...],
    custom_content: str = "",
    reading_url: str = "",
    *,
    rich_media: bool = False,
) -> DeliveryEnvelope:
    if sender.msg.chat is None:
        raise ValueError("missing_destination")
    dest = Destination(
        chat_id=sender.msg.chat.id,
        thread_id=sender.msg.message_thread_id,
        reply_to=sender.msg.id if sender.config.reply_msg else None,
    )
    source = str(getattr(parse_result, "raw_url", "") or "")
    body = "\n\n".join(
        filter(None, ["" if sender.config.hide_desc else str(parse_result.content or ""), custom_content])
    )
    return DeliveryEnvelope(
        dest,
        source,
        "" if sender.config.hide_title else str(parse_result.title or ""),
        body,
        "" if sender.config.hide_source else source,
        reading_url,
        assets,
        rich_slideshow=sender.config.rich_slideshow if rich_media and sender.config.rich_media_mode else None,
    )


async def send_content(sender: MessageSender, envelope: DeliveryEnvelope, mode: str = "preview") -> SendResult:
    request_id = f"{envelope.dest.chat_id}:{sender.msg.id}:{mode}:{envelope.source_id}"
    return await deliver(sender.cli, envelope, request_id)


async def send_raw(
    sender: MessageSender,
    result: PipelineResult,
    reporter: StatusReporter,
    *,
    _t: PreLocaleSelector,
    custom_content: str = "",
) -> bool:
    try:
        assets = await pipeline_assets_async(result.processed_list, str(result.parse_result.raw_url), raw=True)
        await send_content(sender, envelope_for(sender, result.parse_result, assets, custom_content), "raw")
    except Exception as e:
        logger.opt(exception=e).debug("详细堆栈")
        logger.error(f"Raw 模式上传失败: {type(e).__name__}: {e}")
        await reporter.report_error(_t("上传"), e)
        return False
    finally:
        result.cleanup()
    await reporter.dismiss()
    return True


async def send_zip(
    sender: MessageSender,
    result: PipelineResult,
    reporter: StatusReporter,
    *,
    _t: PreLocaleSelector,
    custom_content: str = "",
) -> bool:
    archive: Path | None = None
    try:
        if result.output_dir is None:
            raise ValueError("missing_archive_directory")
        archive = await asyncio.to_thread(pack_dir_to_tar_gz, result.output_dir)
        asset = MediaAsset(
            await asset_key_async(str(result.parse_result.raw_url), 0, [archive]),
            "document",
            archive,
            size=archive.stat().st_size,
        )
        await send_content(sender, envelope_for(sender, result.parse_result, (asset,), custom_content), "zip")
    except Exception as e:
        logger.opt(exception=e).debug("详细堆栈")
        logger.error(f"Zip 模式上传失败: {type(e).__name__}: {e}")
        await reporter.report_error(_t("上传"), e)
        return False
    finally:
        result.cleanup()
        if archive is not None and not bs.debug_skip_cleanup:
            archive.unlink(missing_ok=True)
    await reporter.dismiss()
    return True


async def send_media(
    sender: MessageSender,
    parse_result: AnyParseResult,
    processed_list: list[ProcessedMedia],
    *,
    _t: PreLocaleSelector,
    custom_content: str = "",
) -> CacheEntry | None:
    assets = await pipeline_assets_async(processed_list, str(parse_result.raw_url))
    rich_media = is_rich_media_result(parse_result)
    envelope = envelope_for(sender, parse_result, assets, custom_content, rich_media=rich_media)
    sent = await send_content(sender, envelope)
    if assets and not sent.assets_cached:
        return None  # An already-confirmed replay must not overwrite its asset cache.
    return CacheEntry(
        parse_result=CacheParseResult(title=parse_result.title, content=parse_result.content),
        media=cache_assets(assets, sent.assets_cached),
        rich_media=rich_media,
    )


async def send_cached(sender: MessageSender, entry: CacheEntry, url: str, *, custom_content: str = "") -> None:
    if entry.rich:
        caption = build_caption_by_str(
            entry.parse_result.title,
            entry.parse_result.content,
            url,
            hide_source=sender.config.hide_source,
            custom_content=custom_content,
            hide_title=sender.config.hide_title,
            hide_desc=sender.config.hide_desc,
            rich=True,
        )
        await sender.rich_message(InputRichMessage(markdown=caption))
        return
    parsed = SimpleNamespace(raw_url=url, title=entry.parse_result.title, content=entry.parse_result.content)
    assets = cached_assets(entry.media or [])
    rich_media = entry.rich_media
    if rich_media is None:
        rich_media = any(asset.type in {"photo", "live_photo", "animation"} for asset in assets)
    envelope = envelope_for(sender, parsed, assets, custom_content, entry.telegraph_url or "", rich_media=rich_media)
    await send_content(sender, envelope)
