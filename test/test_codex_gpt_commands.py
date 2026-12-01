from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, PrivateMessageEvent
from nonebot.adapters.onebot.v11.exception import ActionFailed
from nonebot.exception import StopPropagation
from nonebot.message import check_and_run_matcher

import kanamibot.plugins.codex_gpt as codex_gpt
from kanamibot.core import group_manager
from kanamibot.plugins.codex_gpt.session import ImageSessionStore


class CodexGPTCommandTest(unittest.IsolatedAsyncioTestCase):
    async def test_image_command_access(self) -> None:
        member_id, bot_id, superuser_id, qualified_superuser_id = 200, 100, 300, 400
        config = SimpleNamespace(superusers={str(superuser_id), f"onebot:{qualified_superuser_id}"})
        members_without_allowed_owner = [
            {"user_id": member_id, "role": "owner"},
            {"user_id": bot_id, "role": "admin"},
            {"user_id": superuser_id, "role": "admin"},
        ]
        bot_owner = [{"user_id": bot_id, "role": "owner"}]
        superuser_owner = [{"user_id": str(superuser_id), "role": "owner"}]
        qualified_superuser_owner = [{"user_id": qualified_superuser_id, "role": "owner"}]
        for text, group, sender, members, allowed in (
            ("#image draw", False, superuser_id, None, True),
            ("#image help", False, member_id, None, False),
            ("#image draw", True, qualified_superuser_id, None, True),
            ("#img draw", True, member_id, bot_owner, True),
            ("#image draw", True, member_id, superuser_owner, True),
            ("#image draw", True, member_id, qualified_superuser_owner, True),
            ("#image clear", True, member_id, members_without_allowed_owner, False),
            ("#image draw", True, member_id, ActionFailed(retcode=100), False),
            ("#image draw", True, member_id, None, False),
            ("ordinary message", True, member_id, None, False),
        ):
            with self.subTest(text=text, group=group, sender=sender, members=members):
                adapter = SimpleNamespace(
                    config=config,
                    get_name=lambda: "OneBot V11",
                    _call_api=AsyncMock(return_value=members),
                )
                if isinstance(members, ActionFailed):
                    adapter._call_api.side_effect = members
                bot = Bot(adapter, str(bot_id))
                common = dict(
                    time=0,
                    self_id=bot_id,
                    post_type="message",
                    user_id=sender,
                    message_id=1,
                    message=Message(text),
                    raw_message=text,
                    font=0,
                    sender={"user_id": sender},
                )
                if group:
                    common["sender"]["role"] = (
                        "owner" if members is members_without_allowed_owner else "member"
                    )
                    event = GroupMessageEvent(
                        message_type="group", sub_type="normal", group_id=500, **common
                    )
                else:
                    event = PrivateMessageEvent(message_type="private", sub_type="friend", **common)

                with (
                    patch.object(group_manager, "get_driver", return_value=adapter),
                    patch.object(
                        group_manager.group_config,
                        "config",
                        {"500": {"modules": {}, "blacklist": []}},
                    ),
                    patch.object(
                        codex_gpt, "_download_event_images", AsyncMock(return_value=[])
                    ) as download,
                    patch.object(codex_gpt, "_run_image", AsyncMock()) as generate,
                    patch.object(codex_gpt.image_store, "clear", AsyncMock()) as clear,
                    patch.object(codex_gpt.codex_image, "finish", AsyncMock()) as finish,
                ):
                    try:
                        await check_and_run_matcher(codex_gpt.codex_image, bot, event, {})
                    except StopPropagation:
                        pass

                self.assertEqual(download.await_count, int(allowed))
                self.assertEqual(generate.await_count, int(allowed))
                clear.assert_not_awaited()
                finish.assert_not_awaited()
                if group and sender == member_id and text.startswith("#"):
                    adapter._call_api.assert_awaited_once_with(
                        bot, "get_group_member_list", group_id=500, no_cache=True
                    )
                else:
                    adapter._call_api.assert_not_awaited()

    async def test_image_clear_starts_new_session_without_downloading_images(self) -> None:
        for command in ("clear", "reset"):
            with self.subTest(command=command):
                event = SimpleNamespace(message_id=1, user_id=2)
                with (
                    patch.object(
                        codex_gpt, "is_superuser_or_in_owned_group", AsyncMock(return_value=True)
                    ),
                    patch.object(codex_gpt, "_extract_image_payload", return_value=command),
                    patch.object(codex_gpt, "_session_id", return_value="private:2"),
                    patch.object(
                        codex_gpt, "_download_event_images", AsyncMock()
                    ) as download_images,
                    patch.object(codex_gpt.image_store, "clear", AsyncMock()) as clear_session,
                    patch.object(codex_gpt.store, "clear", AsyncMock()) as clear_chat_session,
                    patch.object(codex_gpt.codex_image, "finish", AsyncMock()) as finish,
                    patch.object(codex_gpt, "_reply", return_value="reply:"),
                ):
                    await codex_gpt.handle_codex_image(SimpleNamespace(), event)

                clear_session.assert_awaited_once_with("private:2")
                clear_chat_session.assert_not_awaited()
                download_images.assert_not_awaited()
                finish.assert_awaited_once_with("reply:已清空图片上下文。")

    async def test_gpt_image_never_falls_through_to_chat(self) -> None:
        for payload in ("image", "IMAGE", "image help", "image 画一只猫", "image unknown"):
            with (
                self.subTest(payload=payload),
                patch.object(codex_gpt, "_extract_payload", return_value=payload),
                patch.object(codex_gpt, "_session_id", return_value="private:2"),
                patch.object(codex_gpt, "_reply", return_value=""),
                patch.object(
                    codex_gpt.image_store, "get_model", AsyncMock(return_value="custom-image")
                ),
                patch.object(codex_gpt, "_download_event_images", AsyncMock()) as download,
                patch.object(codex_gpt, "_run_chat", AsyncMock()) as chat,
                patch.object(codex_gpt, "_run_image", AsyncMock()) as generate,
                patch.object(codex_gpt.codex_gpt, "finish", AsyncMock()) as finish,
            ):
                await codex_gpt.handle_codex_gpt(SimpleNamespace(), SimpleNamespace())
                download.assert_not_awaited()
                chat.assert_not_awaited()
                generate.assert_not_awaited()
                reply = finish.call_args.args[0]
                self.assertIn("图片生成用法", reply)
                self.assertIn("当前图片模型：custom-image", reply)

    async def test_image_model_routing_lists_all_models_without_downloading(self) -> None:
        event = SimpleNamespace(message_id=1, user_id=2)
        with tempfile.TemporaryDirectory() as temp_dir:
            image_store = ImageSessionStore(80, Path(temp_dir) / "images.json")
            await image_store.set_model("private:2", "custom-image")
            with (
                patch.object(codex_gpt, "image_store", image_store),
                patch.object(codex_gpt, "_extract_payload", return_value="image model"),
                patch.object(codex_gpt, "_session_id", return_value="private:2"),
                patch.object(codex_gpt, "_reply", return_value=""),
                patch.object(
                    codex_gpt,
                    "_get_models",
                    AsyncMock(
                        return_value=["gpt-5.5", "gpt-image-2", "custom-image"]
                        + [f"custom-{i}" for i in range(65)]
                    ),
                ),
                patch.object(codex_gpt, "_download_event_images", AsyncMock()) as download,
                patch.object(codex_gpt.codex_gpt, "finish", AsyncMock()) as finish,
            ):
                await codex_gpt.handle_codex_gpt(SimpleNamespace(), event)
            download.assert_not_awaited()
            reply = finish.call_args.args[0]
            self.assertIn("当前图片模型：custom-image", reply)
            self.assertIn("1. gpt-5.5", reply)
            self.assertIn("2. gpt-image-2", reply)
            self.assertIn("3. custom-image", reply)
            self.assertIn("68. custom-64", reply)
            self.assertIn("#gpt image model use", reply)

    async def test_image_model_permission_selection_errors_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            image_store = ImageSessionStore(80, Path(temp_dir) / "images.json")
            with (
                patch.object(codex_gpt, "image_store", image_store),
                patch.object(codex_gpt, "SUPERUSER", AsyncMock(return_value=False)) as permission,
                patch.object(
                    codex_gpt,
                    "_get_models",
                    AsyncMock(return_value=["gpt-5.5", "gpt-image-2", "custom-image"]),
                ),
                patch.object(codex_gpt, "_reply", return_value=""),
                patch.object(codex_gpt.codex_gpt, "finish", AsyncMock()) as finish,
                patch.object(codex_gpt.store, "set_model", AsyncMock()) as chat_model,
            ):

                async def command(value):
                    await codex_gpt._handle_image_model_command(
                        SimpleNamespace(), "private:2", value, SimpleNamespace(user_id=2)
                    )

                await command("use 2")
                self.assertIsNone(await image_store.get_model("private:2"))
                self.assertIn("只有 superuser", finish.call_args.args[0])
                permission.return_value = True
                for value, expected in (
                    ("use 2", "gpt-image-2"),
                    ("custom-image", "custom-image"),
                    ("use gpt-5.5", "gpt-5.5"),
                ):
                    await command(value)
                    self.assertEqual(await image_store.get_model("private:2"), expected)
                for invalid in ("use 99", "use nonexistent", "use gpt-", "use"):
                    await command(invalid)
                    self.assertIn("切换图片模型失败", finish.call_args.args[0])
                    self.assertEqual(await image_store.get_model("private:2"), "gpt-5.5")
                await command("reset")
                self.assertIsNone(await image_store.get_model("private:2"))
                chat_model.assert_not_awaited()

    async def test_generation_and_edit_use_selected_model(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            image_store = ImageSessionStore(80, Path(temp_dir) / "images.json")
            with (
                patch.object(codex_gpt, "image_store", image_store),
                patch.object(
                    codex_gpt,
                    "config",
                    SimpleNamespace(is_configured=True, image_model="default-image", api_key=""),
                ),
                patch.object(codex_gpt, "_reply", return_value=""),
                patch.object(codex_gpt.codex_image, "send", AsyncMock()) as send,
                patch.object(
                    codex_gpt.client,
                    "create_image",
                    AsyncMock(
                        return_value=SimpleNamespace(
                            data=b"image", text=None, revised_prompt=None, mime_type="image/png"
                        )
                    ),
                ) as create,
                patch.object(
                    codex_gpt.image_storage, "upload", return_value={"status": "created"}
                ) as upload,
            ):
                for selected_model, images in (
                    ("custom-image", []),
                    ("custom-image", [b"input"]),
                    (None, []),
                ):
                    with self.subTest(selected_model=selected_model, images=images):
                        model = selected_model or "default-image"
                        await image_store.set_model("private:2", selected_model)
                        create.reset_mock()
                        upload.reset_mock()
                        await codex_gpt._run_image(
                            SimpleNamespace(), SimpleNamespace(), "private:2", "draw", images
                        )
                        create.assert_awaited_once()
                        self.assertEqual(create.await_args.kwargs["model"], model)
                        self.assertEqual(create.await_args.kwargs["images"], images)
                        self.assertEqual(
                            [
                                (call.kwargs["media_source"], call.kwargs["model"])
                                for call in upload.call_args_list
                            ],
                            [("qq", model)] * len(images) + [("openai", model)],
                        )
                        self.assertEqual(
                            send.await_args.args[0][-1], codex_gpt.MessageSegment.image(b"image")
                        )


if __name__ == "__main__":
    unittest.main()
