from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import nonebot
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageSegment,
    PrivateMessageEvent,
)

nonebot.init(_env_file=None, superusers={"10001"})
assert nonebot.load_plugin("kanamibot.plugins.link_downloader") is not None

from kanamibot.plugins.link_downloader import handlers  # noqa: E402
from kanamibot.plugins.link_downloader.config import Settings  # noqa: E402
from kanamibot.plugins.link_downloader.extract import (  # noqa: E402
    detect_platform,
    extract_urls_from_message,
    extract_urls_from_text,
)
from kanamibot.plugins.link_downloader.models import (  # noqa: E402
    DownloadBatch,
    DownloadedFile,
    MediaItem,
    MediaType,
    Platform,
    ResolvedMedia,
)
from kanamibot.plugins.link_downloader.parsers.bilibili import (  # noqa: E402
    extract_bilibili_target,
    extract_dynamic_media,
    select_bilibili_streams,
)
from kanamibot.plugins.link_downloader.parsers.twitter import (  # noqa: E402
    extract_tweet_id,
    parse_fxtwitter_payload,
    parse_syndication_payload,
    parse_vxtwitter_payload,
)
from kanamibot.plugins.link_downloader.parsers.weibo import (  # noqa: E402
    extract_weibo_target,
    parse_weibo_status_payload,
)
from kanamibot.plugins.link_downloader.parsers.xiaohongshu import (  # noqa: E402
    extract_xhs_note_id,
    parse_xhs_html,
)
from kanamibot.plugins.link_downloader.service import LinkDownloaderService  # noqa: E402


def _make_private_event(user_id: int, message: Message) -> PrivateMessageEvent:
    return PrivateMessageEvent.model_validate(
        {
            "time": 1700000000,
            "self_id": 999999,
            "post_type": "message",
            "sub_type": "friend",
            "user_id": user_id,
            "message_type": "private",
            "message_id": 1,
            "message": message,
            "original_message": message,
            "raw_message": str(message),
            "font": 0,
            "sender": {"user_id": user_id, "nickname": "tester"},
        }
    )


def _make_group_event(user_id: int, message: Message) -> GroupMessageEvent:
    return GroupMessageEvent.model_validate(
        {
            "time": 1700000000,
            "self_id": 999999,
            "post_type": "message",
            "sub_type": "normal",
            "user_id": user_id,
            "group_id": 88888,
            "message_type": "group",
            "message_id": 2,
            "message": message,
            "original_message": message,
            "raw_message": str(message),
            "font": 0,
            "sender": {"user_id": user_id, "nickname": "tester"},
        }
    )


def test_extract_urls_from_text_and_cards():
    text = (
        "快来看这个视频 https://b23.tv/abc1234，还有这个笔记 "
        "http://xhslink.com/a/xyz999！以及无关链接 https://example.com/foo "
        "和推特 https://x.com/user/status/1234567890。"
    )
    urls = extract_urls_from_text(text)
    assert urls == [
        "https://b23.tv/abc1234",
        "http://xhslink.com/a/xyz999",
        "https://x.com/user/status/1234567890",
    ]
    assert detect_platform("https://www.bilibili.com/video/BV1xx411c7mD") is Platform.BILIBILI
    assert detect_platform("https://xhslink.com/a/xyz") is Platform.XIAOHONGSHU
    assert detect_platform("https://twitter.com/a/status/1") is Platform.TWITTER
    assert detect_platform("https://m.weibo.cn/detail/123") is Platform.WEIBO
    assert detect_platform("https://example.com") is None

    card_payload = json.dumps(
        {"meta": {"detail_1": {"qqdocurl": "https://b23.tv/card999?share_source=copy_web"}}}
    )
    msg = Message([MessageSegment.json(card_payload)])
    assert extract_urls_from_message(msg) == ["https://b23.tv/card999?share_source=copy_web"]


def test_bilibili_target_streams_and_dynamic():
    assert extract_bilibili_target("https://www.bilibili.com/video/BV1xx411c7mD?p=3") == (
        "bvid",
        "BV1xx411c7mD",
        2,
    )
    assert extract_bilibili_target("https://www.bilibili.com/video/av170001") == (
        "aid",
        "170001",
        0,
    )
    assert extract_bilibili_target("https://www.bilibili.com/opus/9876543210") == (
        "dynamic",
        "9876543210",
        0,
    )

    dash_data = {
        "dash": {
            "video": [
                {"height": 2160, "codecs": "hev1", "bandwidth": 5000, "baseUrl": "https://v/4k"},
                {"height": 1080, "codecs": "hev1", "bandwidth": 3000, "baseUrl": "https://v/1080h"},
                {"height": 1080, "codecs": "avc1", "bandwidth": 2500, "baseUrl": "https://v/1080a"},
            ],
            "audio": [
                {"bandwidth": 64000, "baseUrl": "https://a/low"},
                {"bandwidth": 192000, "baseUrl": "https://a/high"},
            ],
        }
    }
    assert select_bilibili_streams(dash_data, max_height=1080) == (
        "https://v/1080a",
        "https://a/high",
    )

    dyn_item = {
        "modules": {
            "module_author": {"name": "UP主"},
            "module_dynamic": {
                "desc": {"text": "转发动态"},
                "major": None,
            },
        },
        "orig": {
            "modules": {
                "module_author": {"name": "原UP"},
                "module_dynamic": {
                    "major": {
                        "type": "MAJOR_TYPE_DRAW",
                        "draw": {
                            "items": [
                                {"src": "https://i0.hdslb.com/bfs/new_dyn/a.jpg"},
                                {"src": "//i0.hdslb.com/bfs/new_dyn/b.png"},
                            ]
                        },
                    }
                },
            }
        },
    }
    author, title, images, bvid = extract_dynamic_media(dyn_item)
    assert author == "UP主"
    assert title == "转发动态"
    assert images == [
        "https://i0.hdslb.com/bfs/new_dyn/a.jpg",
        "https://i0.hdslb.com/bfs/new_dyn/b.png",
    ]
    assert bvid is None


def test_twitter_parsers():
    assert extract_tweet_id("https://x.com/someone/status/189999999999?s=20") == "189999999999"

    fx_payload = {
        "tweet": {
            "text": "quote tweet",
            "author": {"name": "Alice"},
            "media": {},
            "quote": {
                "media": {
                    "photos": [{"url": "https://pbs.twimg.com/media/1.jpg"}],
                    "videos": [{"url": "https://video.twimg.com/ext_tw_video/1.mp4"}],
                }
            },
        }
    }
    resolved = parse_fxtwitter_payload("https://x.com/a/status/1", fx_payload)
    assert resolved is not None
    assert [i.media_type for i in resolved.items] == [MediaType.IMAGE, MediaType.VIDEO]
    assert resolved.notes

    vx_payload = {
        "tweetID": "2",
        "user_name": "Bob",
        "text": "hello",
        "media_extended": [
            {"type": "image", "url": "https://pbs.twimg.com/media/2.png"},
            {"type": "gif", "url": "https://video.twimg.com/tweet_video/2.mp4"},
        ],
    }
    resolved_vx = parse_vxtwitter_payload("https://twitter.com/b/status/2", vx_payload)
    assert resolved_vx is not None
    assert len(resolved_vx.items) == 2
    assert resolved_vx.items[1].media_type is MediaType.VIDEO

    assert parse_syndication_payload(
        "https://x.com/a/status/3", {"__typename": "TweetTombstone"}
    ) is None

    synd_payload = {
        "__typename": "Tweet",
        "id_str": "3",
        "text": "synd",
        "user": {"name": "Carol"},
        "mediaDetails": [
            {"type": "photo", "media_url_https": "https://pbs.twimg.com/media/3.jpg"},
            {
                "type": "video",
                "video_info": {
                    "variants": [
                        {"content_type": "application/x-mpegURL", "url": "https://v/p.m3u8"},
                        {"content_type": "video/mp4", "bitrate": 500, "url": "https://v/low.mp4"},
                        {"content_type": "video/mp4", "bitrate": 2000, "url": "https://v/hi.mp4"},
                    ]
                },
            },
        ],
    }
    resolved_synd = parse_syndication_payload("https://x.com/c/status/3", synd_payload)
    assert resolved_synd is not None
    assert [i.media_type for i in resolved_synd.items] == [MediaType.IMAGE, MediaType.VIDEO]
    assert resolved_synd.items[1].url == "https://v/hi.mp4"


def test_resolved_proxy_adds_default_scheme():
    assert Settings(link_downloader_proxy="127.0.0.1:7897").resolved_proxy() == (
        "http://127.0.0.1:7897"
    )
    assert Settings(link_downloader_proxy="socks5://127.0.0.1:7897").resolved_proxy() == (
        "socks5://127.0.0.1:7897"
    )


def test_xiaohongshu_html_parsers():
    url = "https://www.xiaohongshu.com/explore/65f123450000000001020304?xsec_token=abc"
    assert extract_xhs_note_id(url) == "65f123450000000001020304"

    image_html = (
        "<script>window.__INITIAL_STATE__={"
        '"note":{"noteDetailMap":{"65f123450000000001020304":{"note":{'
        '"title":"测试笔记","extra":undefined,"user":{"nickname":"博主"},'
        '"imageList":[{"urlDefault":"http://sns-webpic-qc.xhscdn.com/a.jpg"}]'
        "}}}}}</script>"
    )
    resolved_img = parse_xhs_html(url, image_html, note_id="65f123450000000001020304")
    assert resolved_img is not None
    assert len(resolved_img.items) == 1
    assert resolved_img.items[0].media_type is MediaType.IMAGE
    assert resolved_img.items[0].url == "https://sns-webpic-qc.xhscdn.com/a.jpg"

    video_html = (
        "<script>window.__INITIAL_STATE__={"
        '"note":{"noteDetailMap":{"65f123450000000001020304":{"note":{'
        '"title":"视频笔记","video":{"media":{"stream":{"h264":['
        '{"height":720,"videoBitrate":1000,"masterUrl":"http://sns-video.xhscdn.com/720.mp4"},'
        '{"height":1080,"videoBitrate":2000,"masterUrl":"http://sns-video.xhscdn.com/1080.mp4"}'
        "]}}}}}}}}</script>"
    )
    resolved_vid = parse_xhs_html(url, video_html, note_id="65f123450000000001020304")
    assert resolved_vid is not None
    assert len(resolved_vid.items) == 1
    assert resolved_vid.items[0].media_type is MediaType.VIDEO
    assert resolved_vid.items[0].url == "https://sns-video.xhscdn.com/1080.mp4"


def test_weibo_target_and_payload():
    assert extract_weibo_target("https://weibo.com/123456789/P1a2B3c4D") == ("status", "P1a2B3c4D")
    assert extract_weibo_target("https://m.weibo.cn/detail/5000000000000000") == (
        "status",
        "5000000000000000",
    )
    assert extract_weibo_target("https://weibo.com/tv/show/1034:500000000000") == (
        "tv",
        "1034:500000000000",
    )
    assert extract_weibo_target("https://video.weibo.com/show?fid=1034:500000000000") == (
        "tv",
        "1034:500000000000",
    )

    payload = {
        "user": {"screen_name": "微博用户"},
        "text_raw": "发个图和视频",
        "pic_ids": ["p1"],
        "pic_infos": {"p1": {"largest": {"url": "https://wx1.sinaimg.cn/large/p1.jpg"}}},
        "page_info": {
            "media_info": {
                "playback_list": [
                    {"play_info": {"mime": "video/mp4", "height": 720, "bitrate": 1000, "url": "https://f.video.weibocdn.com/v720.mp4"}},
                    {"play_info": {"mime": "video/mp4", "height": 1080, "bitrate": 2000, "url": "https://f.video.weibocdn.com/v1080.mp4"}},
                ]
            }
        },
    }
    resolved = parse_weibo_status_payload("https://weibo.com/1/abc", payload)
    assert len(resolved.items) == 2
    assert resolved.items[0].media_type is MediaType.IMAGE
    assert resolved.items[1].media_type is MediaType.VIDEO
    assert resolved.items[1].url == "https://f.video.weibocdn.com/v1080.mp4"


def test_superuser_private_permission_and_auto_rule():
    bot = MagicMock(spec=Bot)
    bot.adapter = SimpleNamespace(get_name=lambda: "OneBot V11")
    bot.config = SimpleNamespace(superusers={"10001"})
    su_private = _make_private_event(10001, Message("https://b23.tv/abc"))
    other_private = _make_private_event(20002, Message("https://b23.tv/abc"))
    su_group = _make_group_event(10001, Message("https://b23.tv/abc"))
    su_command = _make_private_event(10001, Message("#gpt https://b23.tv/abc"))

    assert asyncio.run(handlers._superuser_private(bot, su_private)) is True
    assert asyncio.run(handlers._superuser_private(bot, other_private)) is False
    assert asyncio.run(handlers._superuser_private(bot, su_group)) is False

    assert asyncio.run(handlers._auto_link_rule(su_private)) is True
    assert asyncio.run(handlers._auto_link_rule(su_group)) is False
    assert asyncio.run(handlers._auto_link_rule(su_command)) is False


def test_service_and_handler_send_and_cleanup(tmp_path: Path, monkeypatch):
    work_dir = tmp_path / "job"
    work_dir.mkdir()
    img_path = work_dir / "image_01.jpg"
    vid_path = work_dir / "video_02.mp4"
    img_path.write_bytes(b"\xff\xd8\xff\xd9")
    vid_path.write_bytes(b"fake-mp4")

    batch = DownloadBatch(
        platform=Platform.TWITTER,
        source_url="https://x.com/a/status/1",
        title="t",
        author="a",
        files=[
            DownloadedFile(media_type=MediaType.IMAGE, path=img_path, size_bytes=4),
            DownloadedFile(media_type=MediaType.VIDEO, path=vid_path, size_bytes=8),
        ],
        work_dir=work_dir,
    )

    monkeypatch.setattr(
        handlers.service,
        "resolve_and_download",
        AsyncMock(return_value=batch),
    )

    matcher = AsyncMock()
    asyncio.run(
        handlers._process_urls(
            matcher,
            ["https://x.com/a/status/1"],
            notify_when_empty=False,
        )
    )

    assert matcher.send.await_count == 2
    assert matcher.send.await_args_list[0].args[0].type == "image"
    assert matcher.send.await_args_list[1].args[0].type == "video"
    assert not work_dir.exists()


def test_service_truncates_images_at_limit(tmp_path: Path, monkeypatch):
    settings = Settings(
        link_downloader_max_images=2,
        link_downloader_tmp_dir=str(tmp_path),
    )
    svc = LinkDownloaderService(settings)

    resolved = ResolvedMedia(
        platform=Platform.WEIBO,
        source_url="https://weibo.com/1/abc",
        items=[
            MediaItem(media_type=MediaType.IMAGE, url=f"https://wx1.sinaimg.cn/{i}.jpg")
            for i in range(4)
        ],
    )

    async def fake_parse(platform, url, cfg):
        return resolved

    async def fake_download(item, work_dir, idx, cfg):
        p = work_dir / f"img_{idx}.jpg"
        p.write_bytes(b"img")
        return DownloadedFile(media_type=MediaType.IMAGE, path=p, size_bytes=3)

    monkeypatch.setattr(
        "kanamibot.plugins.link_downloader.service.parse_platform_url",
        fake_parse,
    )
    monkeypatch.setattr(
        "kanamibot.plugins.link_downloader.service.download_media_item",
        fake_download,
    )

    batch = asyncio.run(svc.resolve_and_download("https://weibo.com/1/abc"))
    assert batch is not None
    assert len(batch.files) == 2
    assert any("跳过其余 2 张" in note for note in batch.notes)
    svc.cleanup(batch)
    assert batch.work_dir is not None and not batch.work_dir.exists()
