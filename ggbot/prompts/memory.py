"""长期记忆的提炼与取代判定提示词。

这两段只服务后台 LLM 任务（次要模型优先），不参与对话人设。
"""

from __future__ import annotations

from ggbot.llm.memory_types import IMPORTANCE_MAX, IMPORTANCE_MIN

EXTRACT_SYSTEM = "你负责从聊天记录里沉淀长期记忆，只输出 JSON 数组。"
RECONCILE_SYSTEM = "你负责合并与更新长期记忆，只输出 JSON 数组。"


def extract_prompt(text: str, max_items: int) -> str:
    """从一段历史对话中提炼值得长期记住的事实。

    返回结构化条目 {content, kind, subject, importance, expires_in_days}：
    kind 分 profile（某个人的当前状态）与 event（发生过的一件事），subject 是"关于谁"，
    expires_in_days 只给自带截止期的事（"周五交稿"），其余留 None 表示不过期。
    宁缺毋滥：一段聊天通常只有一两条值得记，提多了库会被琐碎事实淹掉。
    """
    return (
        "下面是带时间、会话和发送者标签的聊天记录。请提取值得长期记住的信息，每条一个对象：\n"
        "- content：一句完整的中文，自带主语，脱离上下文也能看懂\n"
        '- kind："profile" = 某个人的当前状态（叫法、身份、喜好、脾气、住处、最近在忙的事）；'
        '"event" = 发生过的一件事（约定、决定、已经发生的时刻）\n'
        "- subject：这条是关于谁的，抄聊天记录里发送者标签的完整写法（如 `小明#54019C24`）；"
        "没有 #id 时才写裸名字；说不清是谁就留空\n"
        "- 不同 [群聊…]/[私聊…] 里的同名的人不是同一个人：subject 必须带 id，别把 A 群的事写到 B 群的人身上\n"
        f"- importance：{IMPORTANCE_MIN}-{IMPORTANCE_MAX}，默认 2；关系到约定/状态变化给 3，对方明确说过重要给 4-5\n"
        '- expires_in_days：自带截止日期的事（如"周五交稿""下周三考试"）给天数，其余留空\n'
        "宁缺毋滥：不记寒暄、口头禅、玩笑、一次性问答和重复内容；同一个人这一段只出一条 profile（写最新状态）；"
        "没有后续意义的事不记；不要猜测或编造。\n"
        f"只输出 JSON 数组，最多 {max_items} 条；没有值得记的就输出 []。\n\n" + text
    )


def reconcile_prompt(items: list[dict], known: list[dict]) -> str:
    """新记忆连同库里相关的旧条目交给模型，判每条该怎么办（写入前的取代判定）。

    返回 [{"i":序号,"action":"new|update|drop","target":旧编号,"content":最终说法,"retire":[旧编号]}]
    """
    old_lines = "\n".join(
        f"{k['n']}. [{k['kind']}{'/' + k['subject'] if k.get('subject') else ''}] {k['content']}"
        for k in known
    )
    new_lines = "\n".join(
        f"{it['i']}. [{it['kind']}{'/' + it['subject'] if it.get('subject') else ''}] {it['content']}"
        for it in items
    )
    return (
        "已有记忆：\n" + old_lines + "\n\n新记忆：\n" + new_lines +
        "\n\n对每条新记忆输出一个对象，按这个口径判：\n"
        '- action="new"：库里没有说过这件事，写进去\n'
        '- action="update"：和某个已有条目（target 填它的编号）说的是同一件事，'
        "content 给合并后的最终说法，不要重复写两条\n"
        '- action="drop"：不值得单独记（跟已有条目重复、寒暄、没有信息量）\n'
        "- retire：这条新记忆让哪些已有条目作废（状态已经变了、约定已经完成、说法互相矛盾），"
        "填它们的编号数组；没有就留空\n"
        '已有条目只有被明确推翻或已经完成时才 retire，不要因为"不太相关"就删。\n'
        '只输出 JSON 数组：[{"i":1,"action":"new","content":"","retire":[]}, ...]'
    )
