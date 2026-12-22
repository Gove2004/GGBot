"""回归：昵称/引用提取、botpy parser 注入、sender_name 落库、上下文里「谁在说话」的标注。

上下文里每条都带 `[昵称#8位id]`：昵称会改也会撞车，id 尾巴才是同一个人；
归档提炼那一路只用裸昵称，免得 subject 被写成 `小明#AAAAAAAA`。
"""
import asyncio
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import REPLY_ANSWERED, Storage
from ggbot.core.outbound import Outbound
from ggbot.core.presence.context import fmt_archive, fmt_user_messages, sender_label
from ggbot.util.text import strip_context_tags
from ggbot.qq.bot import (
    QQBot,
    _RichC2CMessage,
    _RichGroupMessage,
    attach_marker,
    attachment_summary,
    clean_content,
    extract_quote,
)

GROUP_OPENID = "G" * 32
MEMBER_OPENID = "A" * 32
AT_ID = "B" * 32

QUOTE_ELEMENTS = [
    {
        "message_type": 103,
        "content": "被引用的原始消息 <faceType=1,faceId=\"427\",ext=\"base64\">",
        "msg_elements": [
            {"message_type": 103, "content": "更深层的引用文本"},
        ],
    }
]


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


# 1. clean_content / extract_quote
check("clean_at", clean_content("<@%s> 你好" % AT_ID) == "@BBBB 你好")
check("clean_at_self", clean_content("<@%s> 你好" % AT_ID, bot_openid=AT_ID) == "你好")


class _Mention:
    def __init__(self, mid, name):
        self.id, self.username = mid, name


check("clean_at_named",
      clean_content("<@%s> 看图" % AT_ID, [_Mention(AT_ID, "小明")], bot_openid="C" * 32)
      == "@小明 看图")
check("clean_at_self_with_other",
      clean_content("<@%s> <@%s> 来" % (AT_ID, "C" * 32),
                    [_Mention("C" * 32, "小红")], bot_openid=AT_ID) == "@小红 来")
check("extract_quote", extract_quote(QUOTE_ELEMENTS) == "被引用的原始消息 [表情]")
check("extract_quote_nested", extract_quote([{"msg_elements": QUOTE_ELEMENTS}]) == "被引用的原始消息 [表情]")
check("extract_quote_empty", extract_quote([]) == "")

# 2. 富消息模型保留昵称/引用
group_payload = {
    "id": "m1",
    "content": "<@%s> 你看这个" % AT_ID,
    "group_openid": GROUP_OPENID,
    "author": {"member_openid": MEMBER_OPENID, "username": "小明"},
    "msg_elements": QUOTE_ELEMENTS,
    "message_type": 103,
    "timestamp": "2026-10-28T12:00:00Z",
}
gm = _RichGroupMessage(api=None, event_id="e1", data=group_payload)
check("rich_username", gm.username == "小明", gm.username)
check("rich_quote", gm.quote_text.startswith("被引用的原始消息"))
check("rich_base_fields", gm.id == "m1" and gm.group_openid == GROUP_OPENID)

c2c_payload = {
    "id": "m2",
    "content": "在吗",
    "author": {"user_openid": MEMBER_OPENID, "username": "小红"},
    "msg_elements": [],
}
cm = _RichC2CMessage(api=None, event_id="e2", data=c2c_payload)
check("rich_c2c_username", cm.username == "小红")

# 3. parser 注入：事件名 → _Rich*Message
class FakeState:
    def __init__(self):
        self.parsers = {}
        self.api = None
        self.events = []

    def _dispatch(self, event, obj):
        self.events.append((event, obj))


class FakeConn:
    def __init__(self):
        self.state = FakeState()


class FakeBot:
    def __init__(self):
        self._connection = FakeConn()
        self.cfg = {}


fake = FakeBot()
QQBot._register_message_parsers(fake)
state = fake._connection.state
check("parser_registered", set(state.parsers) >= {
    "group_at_message_create", "group_message_create", "c2c_message_create"
})
state.parsers["group_message_create"]({"id": "e3", "d": group_payload})
state.parsers["c2c_message_create"]({"id": "e4", "d": c2c_payload})
check("parser_dispatch_group", state.events[0][0] == "group_message_create"
      and isinstance(state.events[0][1], _RichGroupMessage))
check("parser_dispatch_c2c", state.events[1][0] == "c2c_message_create"
      and isinstance(state.events[1][1], _RichC2CMessage))
check("parser_keeps_quote", state.events[0][1].quote_text.startswith("被引用的原始消息"))

# 4. _normalize：sender_name + 引用前缀；C2C sender 为真实 openid
class Cfg:
    qq = {"bot_openid": AT_ID}
    storage_cfg = {}
    temp_dir = Path(tempfile.gettempdir())

bot = object.__new__(QQBot)
bot.cfg = Cfg()
bot.temp_dir = Cfg.temp_dir
inbound = asyncio.run(bot._normalize(gm, is_at=True, passive_ok=True))
check("normalize_name", inbound["sender_name"] == "小明")
check("normalize_sender", inbound["sender"] == MEMBER_OPENID)
check("normalize_content", inbound["content"].startswith("[引用 被引用的原始消息 [表情]] 你看这个"),
      inbound["content"])

c2c_inbound = asyncio.run(bot._normalize(cm, is_at=True, passive_ok=True))
check("normalize_c2c_sender", c2c_inbound["sender"] == MEMBER_OPENID)
check("normalize_c2c_name", c2c_inbound["sender_name"] == "小红")

# 4b. 富媒体消息：无文本时内容带 [图片 8 位短标识] 标记（与 temp 落地文件对得上）
media_payload = {
    "id": "m3",
    "content": "",
    "group_openid": GROUP_OPENID,
    "author": {"member_openid": MEMBER_OPENID, "username": "小明"},
    "attachments": [{"content_type": "image/gif", "filename": "cat.gif"}],
    "msg_elements": [],
}
mm = _RichGroupMessage(api=None, event_id="e5", data=media_payload)
marker = attach_marker("image/gif", "cat.gif")
check("attachment_summary_marker", marker == "[图片 cat]" and attachment_summary(mm.attachments) == marker,
      attachment_summary(mm.attachments))
media_inbound = asyncio.run(bot._normalize(mm, is_at=True, passive_ok=True))
check("normalize_media_content", media_inbound["content"] == marker,
      media_inbound["content"])

# 5. storage：sender_name 读写与两条时间线的默认值
with tempfile.TemporaryDirectory() as td:
    st = Storage(Path(td) / "sender.db")
    sid = st.get_or_create_session("group:" + GROUP_OPENID, "group")
    st.add_message(sid, "user", MEMBER_OPENID, "新消息", sender_name="小明")
    rows = st.get_recent_messages(sid, 10)
    check("storage_sender_name", rows[-1]["sender_name"] == "小明", rows[-1]["sender_name"])
    check("new_user_msg_defaults",
          (rows[-1]["read_state"], rows[-1]["reply_state"]) == ("unread", "waiting"), rows[-1])

    # 同名 @：纯昵称命中多个 openid 就不猜，带 #8位短 id 才能精确定位
    st.add_message(sid, "user", "B" * 32, "撞名", sender_name="小明")
    check("sender_ambiguous_none", st.find_sender_openid("小明", sid) is None)
    check("sender_tag_resolves", st.find_sender_openid("小明", sid, "AAAAAAAA") == MEMBER_OPENID)
    check("sender_other_tag_resolves", st.find_sender_openid("小明", sid, "BBBBBBBB") == "B" * 32)

    # 弱模型适配：它把上下文标签「昵称#短id」整段抄来，或只甩一个短 id，都要接住
    check("weak_embedded_tag4", st.find_sender_openid("小明#AAAA") == MEMBER_OPENID)
    check("weak_embedded_tag8", st.find_sender_openid("小明#AAAAAAAA") == MEMBER_OPENID)
    check("weak_embedded_other", st.find_sender_openid("小明#BBBB") == "B" * 32)
    check("weak_embedded_at", st.find_sender_openid("@小明#AAAA") == MEMBER_OPENID)
    check("weak_bare_tag4", st.find_sender_openid("AAAA") == MEMBER_OPENID)
    check("weak_bare_tag8", st.find_sender_openid("BBBBBBBB") == "B" * 32)
    check("weak_tag_miss_none", st.find_sender_openid("小明#CCCC") is None)
    check("weak_malformed_none", st.find_sender_openid("小明#") is None)

    # 只读不回只动还挂着 waiting 的行：已经回过的，不能被「再读一遍」抹掉结果
    st.add_message(sid, "user", MEMBER_OPENID, "回过了", msg_id="mq1")
    st.finish_backlog(["mq1"], REPLY_ANSWERED)
    check("mark_read_keeps_answered", st.mark_backlog_read(["mq1"]) == 0)
    after = {m["msg_id"]: (m["read_state"], m["reply_state"])
             for m in st.get_recent_messages(sid, 50) if m["msg_id"] == "mq1"}
    check("mark_read_result_untouched", after["mq1"] == ("read", "answered"), after)
    st.add_message(sid, "user", MEMBER_OPENID, "没回过", msg_id="mq2")
    check("mark_read_takes_waiting", st.mark_backlog_read(["mq2"]) == 1)
    st.close()

# 6. 聊天历史只显示昵称（不带 #id）；归档提炼内部仍用 sender_label 锚定 subject
msgs = [
    {"sender": MEMBER_OPENID, "sender_name": "小明", "content": "你好",
     "ts": "2026-11-30 00:14:00"},
    {"sender": "C" * 32, "sender_name": None, "content": "无昵称",
     "ts": "2026-11-30 09:05:00"},
    {"sender": "D" * 32, "sender_name": "小明", "content": "撞昵称的另一个人",
     "ts": "2026-11-30 21:30:00"},
]
text = fmt_user_messages(msgs)
check("fmt_pipe_no_time", "小明|你好" in text and "00:14" not in text, text)
check("fmt_pipe_name", "小明|你好" in text and "#" not in text.split("|")[0], text)
check("fmt_fallback", "CCCC|无昵称" in text, text)
check("fmt_same_name_plain", "小明|撞昵称的另一个人" in text and "#" not in text, text)
check("sender_label_fallback", sender_label(msgs[1]) == "CCCC")
check("sender_label_tagged", sender_label(msgs[0]) == "小明#AAAA")
# 归档提炼那一路不带标签：subject 要的是「谁」，不是「谁#id」
check("archive_with_tag", fmt_archive([msgs[0]]) == "[00:14] [系统#0000] [小明#AAAA] 你好",
      fmt_archive([msgs[0]]))
# 出站剥上下文标签：没有可用时间时上下文写 [--:--]，照抄回来也要剥掉
check("strip_dash_time", strip_context_tags("[--:--] [群聊#ABCD] [我] 早安") == "早安",
      strip_context_tags("[--:--] [群聊#ABCD] [我] 早安"))

# 7. 入库的展示名以 actors 表为准（面板/权限页改过的叫法优先于这次带来的 QQ 昵称）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_startup_online import inbound as pm_inbound, make_pm  # noqa: E402


async def actor_priority():
    storage, pm = make_pm({"start_online": False}, db=Path(td2) / "actor.db")
    try:
        storage.set_actor("u9", 2, name="阿星")
        m = pm_inbound("n1")
        await pm.handle_message(m)  # 带过来的 QQ 昵称是「小星」
        sid = storage.get_or_create_session("group:STARTUPT", "group")
        row = [r for r in storage.get_recent_messages(sid, 10) if r.get("msg_id") == "n1"][-1]
        unregistered = pm_inbound("n2", content="没登记过")
        unregistered["sender"] = "zz"
        await pm.handle_message(unregistered)
        row2 = [r for r in storage.get_recent_messages(sid, 10) if r.get("msg_id") == "n2"][-1]
        return row, row2
    finally:
        storage.close()


with tempfile.TemporaryDirectory() as td2:
    r1, r2 = asyncio.run(actor_priority())
check("actors_name_wins", r1["sender_name"] == "阿星", r1["sender_name"])
check("unregistered_keeps_qq_name", r2["sender_name"] == "小星", r2["sender_name"])


class MissingStore:
    def find_sender_openid(self, name, sid=None, tag=None):
        return None


out = SimpleNamespace(storage=MissingStore())
check("mention_fallback_strips_tag",
      Outbound._apply_mentions(out, "@小明#AAAA 你看", {"session_id": "group:x"}),
      "@小明 你看")

print("ALL PASS")
