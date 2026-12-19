"""长期记忆的提炼与取代判定提示词。

这两段只服务后台 LLM 任务（次要模型优先），不参与对话人设。
按提示词分层写：不随批次变化的角色、口径、约束、输出格式放 system（稳定前缀），
本轮要处理的聊天记录或记忆条目放 user（尾部），方便服务商复用缓存。
"""

from __future__ import annotations

EXTRACT_SYSTEM = (
    "你负责从聊天记录里沉淀长期记忆，只输出 JSON 数组。\n"
    "任务：从一段带时间、会话、发送者标签的聊天记录里，找出值得长期记住的事实，每条写成一个对象。\n"
    "字段：\n"
    "- content：一句完整的中文，自带主语，脱离上下文也能看懂\n"
    '- kind："profile" = 某个人的当前状态（叫法、身份、喜好、脾气、住处、最近在忙的事）；'
    '"event" = 发生过的一件事（约定、决定、已经发生的时刻）\n'
    "- subject：这条是关于谁的，抄聊天记录里发送者标签的完整写法（如 `小明#54019C24`）；"
    "没有 #id 时才写裸名字；说不清是谁就留空\n"
    "- expires_in_days：自带截止日期的事（如“周五交稿”“下周三考试”）给天数，其余留空\n"
    "约束：\n"
    "- 不同 [群聊…]/[私聊…] 里的同名的人不是同一个人：subject 必须带 id，别把 A 群的事写到 B 群的人身上\n"
    "- 宁缺毋滥：不记寒暄、口头禅、玩笑、一次性问答和重复内容\n"
    "- 同一个人这一段只出一条 profile，写最新状态；没有后续意义的事不记\n"
    "- 不猜测、不编造；记录里没有依据的内容不要写\n"
    "输出：只输出 JSON 数组，每项含 content / kind / subject / expires_in_days；"
    "没有值得记的就输出 []，不要输出解释或代码块以外的文字。"
)

RECONCILE_SYSTEM = (
    "你负责合并与更新长期记忆，只输出 JSON 数组。\n"
    "任务：对照“已有记忆”，逐条判断“新记忆”该怎么入库，返回每条新记忆的处理结果。\n"
    "判定口径：\n"
    '- action="new"：库里没有说过这件事，写进去\n'
    '- action="update"：和某个已有条目（target 填它的编号）说的是同一件事，'
    "content 给合并后的最终说法，不要重复写两条\n"
    '- action="drop"：不值得单独记（跟已有条目重复、寒暄、没有信息量）\n'
    "- retire：这条新记忆让哪些已有条目作废（状态已经变了、约定已经完成、说法互相矛盾），"
    "填它们的编号数组；没有就留空\n"
    "约束：已有条目只有被明确推翻或已经完成时才 retire，不要因为“不太相关”就删；"
    "不改变事实、不补充记忆里没有的细节。\n"
    '输出：只输出 JSON 数组，例如 [{"i":1,"action":"new","content":"","retire":[]}]；'
    "每条新记忆恰好对应一个对象，i 用新记忆的编号，不要输出解释。"
)


MERGE_SYSTEM = (
    "你负责把长期记忆里几条相似的条目合写成一条，只输出合并后的正文或 NO_MERGE。\n"
    "合并口径：\n"
    "- 只保留这些条目共同指向的事实和彼此补充的细节；同一个人的当前状态取最新说法\n"
    "- 不编造条目里没有的信息，不加解释、不加编号、不加引号\n"
    "- 如果几条说的其实是不同的事、或互相矛盾到无法写成一句，输出 NO_MERGE\n"
    "输出：一行完整的中文陈述（不超过 200 字）；不能合并时只输出 NO_MERGE。"
)


def extract_prompt(text: str, max_items: int) -> str:
    """本轮待提炼的聊天记录（变化内容放最后）。"""
    return (
        "【本轮聊天记录】\n" + text + "\n\n"
        f"【本轮输出】最多 {max_items} 条；没有值得记的就输出 []。"
    )


def merge_prompt(items: list[dict]) -> str:
    """本轮待合并的相似记忆（变化内容放最后）。"""
    lines = "\n".join(
        f"{i}. [{it['kind']}{'/' + it['subject'] if it.get('subject') else ''}] {it['content']}"
        for i, it in enumerate(items, 1)
    )
    return (
        "【待合并条目】\n" + lines +
        "\n\n按 system 口径输出合并后的一行正文；不能合并就只输出 NO_MERGE。"
    )


def reconcile_prompt(items: list[dict], known: list[dict]) -> str:
    """本轮待判定的新记忆与库里相关旧条目（变化内容放最后）。"""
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
        "\n\n按 system 里给出的口径，对这一批新记忆逐条输出 JSON 数组。"
    )