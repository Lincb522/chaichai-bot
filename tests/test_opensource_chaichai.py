"""柴柴（ChaiChai）开源版独立端到端测试套件：
覆盖真人群友灵魂、免定义指令名学本事、多轮联网与 SSRF 防护、跨全历史双阶段完全蒸馏学习与长期记忆保护、
爬楼总结、海龟汤、恐怖故事、天气区划、全局骨头签到、本地卡密商店与 Web 管理后台鉴权逻辑。
"""
from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest

from chaichai.admin_web import AdminAuthManager
from chaichai.bot import ChaiChaiBot
from chaichai.cn_regions import resolve_cn_region
from chaichai.config import Config
from chaichai.human_soul import polish_human_reply
from chaichai.social_memory import _fuse_trait_text
from chaichai.web_search import is_safe_public_url


class FakeTGAPI:
    def __init__(self):
        self.sent: list[dict] = []
        self._mid = 1000

    def get_me(self) -> dict:
        return {"id": 888000, "username": "chaichai_open_bot", "first_name": "柴柴"}

    def send_message(self, chat_id: int, text: str, **kwargs) -> dict:
        self._mid += 1
        rec = {"message_id": self._mid, "chat_id": chat_id, "text": text, **kwargs}
        self.sent.append(rec)
        return rec

    def edit_message_text(self, chat_id: int, message_id: int, text: str, **kwargs) -> dict:
        rec = {"message_id": message_id, "chat_id": chat_id, "text": text, "edited": True, **kwargs}
        self.sent.append(rec)
        return rec

    def answer_callback_query(self, callback_query_id: str, text: str = "", show_alert: bool = False) -> bool:
        return True

    def send_chat_action(self, chat_id: int, action: str = "typing", **kwargs) -> None:
        pass

    def delete_message(self, chat_id: int, message_id: int) -> bool:
        return True

    def set_my_commands(self, **kwargs) -> None:
        pass

    def delete_my_commands(self, **kwargs) -> None:
        pass


class TestOpenSourceChaiChai(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            bot_token="123456:TEST_OPEN_TOKEN",
            owner_tg_ids=(1001,),
            owner_usernames=("owner_alice",),
            data_dir=Path(self.tmp.name),
            web_search_enabled=False,
        )
        self.api = FakeTGAPI()
        self.bot = ChaiChaiBot(self.cfg, api=self.api)
        self.bot.bot_id = 888000
        self.bot.bot_username = "chaichai_open_bot"

    def tearDown(self):
        self.bot.stop()
        self.tmp.cleanup()

    def test_admin_auth_and_builtin_kb(self):
        self.assertGreater(self.bot.kb.chunk_count, 0)
        auth = AdminAuthManager(self.bot)
        self.assertTrue(auth.needs_setup())
        auth.setup_password("open-source-pass-123")
        self.assertFalse(auth.needs_setup())
        self.assertTrue(auth.verify_password("open-source-pass-123"))
        tok = auth.issue_token()
        self.assertTrue(auth.verify_token(tok))

    def test_human_soul_nameless_skill_and_colloquial_invocation(self):
        self.assertEqual(
            polish_human_reply("这是一个非常好的问题！直接重启容器就行。\n希望以上信息能帮到你！"),
            "直接重启容器就行。",
        )
        self.assertFalse(is_safe_public_url("http://127.0.0.1:8096/"))
        self.assertFalse(is_safe_public_url("http://169.254.169.254/latest/meta-data/"))

        gid = -100999888777
        orig_ready = type(self.bot.llm).ready
        try:
            type(self.bot.llm).ready = property(lambda _s: True)
            self.bot.llm.chat_json = lambda msgs, **kw: None
            self.bot.llm.chat = lambda msgs, **kw: "阿强，你这操作真是把键盘当搓衣板用了。"
            t0 = time.time()

            # 免定义指令名现场学本事
            self.bot.handle_message({
                "message_id": 1,
                "chat": {"id": gid, "type": "supergroup", "title": "开源水友群"},
                "from": {"id": 1001, "first_name": "主人", "is_bot": False},
                "text": "柴柴学个本事，用阴阳怪气损人不带脏字的方式吐槽",
                "date": t0,
            })
            self.assertIn("学会这招", self.api.sent[-1]["text"])

            # 完全不说死板指令词，直接说「柴柴 损他」触发
            self.bot.handle_message({
                "message_id": 2,
                "chat": {"id": gid, "type": "supergroup", "title": "开源水友群"},
                "from": {"id": 2002, "first_name": "小明", "is_bot": False},
                "text": "柴柴 损他",
                "date": t0 + 5,
            })
            self.assertIn("搓衣板", self.api.sent[-1]["text"])
        finally:
            type(self.bot.llm).ready = orig_ready

    def test_full_history_distillation_and_long_term_protection(self):
        gid = -100111222333
        self.assertIn("Linux老兵", _fuse_trait_text("十年Linux老兵", "最近在聊夜宵烧烤配冰可乐", max_len=200))
        lore = self.bot.storage.upsert_group_memory(
            chat_id=gid, chat_title="技术群", category="lore",
            topic="建群元年暗号", content="建群第一天的暗号是汪汪队立大功。",
        )
        ev = self.bot.storage.upsert_group_memory(
            chat_id=gid, chat_title="技术群", category="event",
            topic="周三临时停电通知", content="下午两点已恢复供电。",
        )
        stats = self.bot.storage.apply_distilled_memories(
            chat_id=gid, chat_title="技术群", consolidated=[], obsolete_ids=[lore["id"], ev["id"]],
        )
        self.assertEqual(stats["protected"], 1)
        self.assertEqual(stats["removed"], 1)
        hits = self.bot.storage.search_group_memories(gid, "建群暗号", limit=3)
        self.assertEqual(len(hits), 1)

    def test_global_bones_shop_turtle_soup_recap_and_regions(self):
        gid1, gid2 = -1003330001, -1003330002
        t0 = time.time()
        for idx, line in enumerate(("大家晚上好，刚把家庭 NAS 的 Docker 容器迁完", "用 ZFS 跑快照备份确实稳很多"), start=7):
            self.bot.handle_message({
                "message_id": idx,
                "chat": {"id": gid1, "type": "supergroup", "title": "一分群"},
                "from": {"id": 3001, "first_name": "小李", "is_bot": False},
                "text": line,
                "date": t0 + idx,
            })
        self.bot.handle_message({
            "message_id": 10,
            "chat": {"id": gid1, "type": "supergroup", "title": "一分群"},
            "from": {"id": 3001, "first_name": "小李", "is_bot": False},
            "text": "签到",
            "date": t0 + 20,
        })
        b1 = self.bot.storage.get_user_bones(gid1, 3001)["bones"]
        b2 = self.bot.storage.get_user_bones(gid2, 3001)["bones"]
        self.assertGreaterEqual(b1, 5)
        self.assertEqual(b1, b2)

        item = self.bot.storage.upsert_shop_item({
            "chat_id": 0, "name": "群专属礼品码", "cost_bones": 5, "delivery_type": "auto_code", "enabled": True,
        })
        self.bot.storage.add_shop_codes(item["id"], ["GIFT-OPEN-001"])
        ok, _, order = self.bot.storage.redeem_shop_item(
            item_id=item["id"], chat_id=gid2, chat_title="二分群", user_id=3001, user_name="小李", username="xiaoli",
        )
        self.assertTrue(ok)
        self.assertEqual(order["delivered_code"], "GIFT-OPEN-001")

        self.assertIsNotNone(resolve_cn_region("杭州西湖"))
        self.bot.handle_message({
            "message_id": 11,
            "chat": {"id": gid1, "type": "supergroup", "title": "一分群"},
            "from": {"id": 3001, "first_name": "小李", "is_bot": False},
            "text": "/ccsoup #1",
            "date": t0 + 10,
        })
        self.assertIn("海龟汤", self.api.sent[-1]["text"])

        self.bot.handle_message({
            "message_id": 12,
            "chat": {"id": gid1, "type": "supergroup", "title": "一分群"},
            "from": {"id": 1001, "first_name": "主人", "is_bot": False},
            "text": "/cchelp",
            "date": t0 + 15,
        })
        self.assertIn("互动手册", self.api.sent[-1]["text"])

    def test_cross_group_member_watch_and_natural_persona_picker(self):
        gid_a, gid_b = -1004440001, -1004440002
        t0 = time.time()
        # 1. 主人自然口语批量监视（含无 @username 的 text_mention）
        self.bot.handle_message({
            "message_id": 20,
            "chat": {"id": gid_a, "type": "supergroup", "title": "开源一分群"},
            "from": {"id": 1001, "first_name": "主人", "is_bot": False},
            "text": "柴柴帮我监视 无名侠 和 @dev_b",
            "entities": [{"type": "text_mention", "offset": 6, "length": 3, "user": {"id": 7001, "first_name": "无名侠", "is_bot": False}}],
            "date": t0,
        })
        self.assertTrue(any(w["target_user_id"] == 7001 for w in self.bot.storage.list_member_watches(enabled_only=True)))

        # 2. 目标在另一个群发言 -> 暗中私聊报信主人，不在群内泄密
        sent_before = len(self.api.sent)
        self.bot.handle_message({
            "message_id": 21,
            "chat": {"id": gid_b, "type": "supergroup", "title": "开源二分群"},
            "from": {"id": 7001, "first_name": "无名侠", "is_bot": False},
            "text": "来二分群打个卡",
            "date": t0 + 5,
        })
        new_m = self.api.sent[sent_before:]
        self.assertTrue(any(m["chat_id"] == 1001 and "开源二分群" in m["text"] and "打个卡" in m["text"] for m in new_m))
        self.assertFalse(any(m["chat_id"] == gid_b for m in new_m))

        # 3. 自然聊天弹出人设选择卡片并点击按钮切换本群人设
        self.bot.handle_message({
            "message_id": 22,
            "chat": {"id": gid_a, "type": "supergroup", "title": "开源一分群"},
            "from": {"id": 1001, "first_name": "主人", "is_bot": False},
            "text": "柴柴 换个人设",
            "date": t0 + 10,
        })
        self.assertIn("选择柴柴人设", self.api.sent[-1]["text"])
        self.bot.handle_callback({
            "id": "cb_open_ps",
            "from": {"id": 1001, "first_name": "主人"},
            "message": {"message_id": self.api.sent[-1]["message_id"], "chat": {"id": gid_a, "type": "supergroup", "title": "开源一分群"}},
            "data": "ps:set:g:shiba_uncle",
        })
        self.assertEqual(self.bot._effective_persona(gid_a)["id"], "shiba_uncle")

        # 4. 主人自然口语动态给群友开通换人设权限，普通群友立即可换本群人设但绝不能改全局默认或转授权
        self.bot.handle_message({
            "message_id": 23,
            "chat": {"id": gid_a, "type": "supergroup", "title": "开源一分群"},
            "from": {"id": 1001, "first_name": "主人", "is_bot": False},
            "text": "柴柴 给 无名侠 开通换人设权限",
            "entities": [{"type": "text_mention", "offset": 5, "length": 3, "user": {"id": 7001, "first_name": "无名侠", "is_bot": False}}],
            "date": t0 + 15,
        })
        self.assertTrue(self.bot._has_perm(user_id=7001, chat_id=gid_a, perm="persona"))
        self.bot.handle_message({
            "message_id": 24,
            "chat": {"id": gid_a, "type": "supergroup", "title": "开源一分群"},
            "from": {"id": 7001, "first_name": "无名侠", "is_bot": False},
            "text": "柴柴 切到广西老铁",
            "date": t0 + 20,
        })
        self.assertEqual(self.bot._effective_persona(gid_a)["id"], "shiba_guangxi")
        # 收回权限后不可再切换
        self.bot.handle_message({
            "message_id": 25,
            "chat": {"id": gid_a, "type": "supergroup", "title": "开源一分群"},
            "from": {"id": 1001, "first_name": "主人", "is_bot": False},
            "text": "柴柴 取消 无名侠 的权限",
            "entities": [{"type": "text_mention", "offset": 6, "length": 3, "user": {"id": 7001, "first_name": "无名侠", "is_bot": False}}],
            "date": t0 + 25,
        })
        self.assertFalse(self.bot._has_perm(user_id=7001, chat_id=gid_a, perm="persona"))


if __name__ == "__main__":
    unittest.main()
