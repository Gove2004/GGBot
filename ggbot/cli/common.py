"""CLI 公共辅助：终端输出截断、确认、会话引用解析、消息表与 LLM 构造。"""

from __future__ import annotations

from ggbot.core.config import Config
from ggbot.core.storage import Storage
from ggbot.util.session import session_label


def _clip(s: str | None, n: int = 48) -> str:
    s = (s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# 消息的回复结果与出站走的路，终端里说人话（已回过的不标，历史行不必逐条喊「成功」）
_REPLY_FLAG = {"waiting": " [待处理]", "failed": " [回复失败]", "skipped": " [没接话]"}
_SEND_VIA = {"passive": "被动回复", "proactive": "主动发送", "fallback": "降级主动"}


def _confirm(prompt: str) -> bool:
    try:
        return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes", "是")
    except EOFError:
        return False


def _resolve_session(storage: Storage, ref: str) -> str:
    ref = (ref or "").strip()
    if not ref:
        raise SystemExit("会话引用不能为空")
    ref_low = ref.lower()
    sessions = storage.list_sessions(1000)
    for s in sessions:
        if s["id"] == ref:
            return ref
    matches = [
        s["id"]
        for s in sessions
        if session_label(s["id"]).lower() == ref_low
        or s["id"].split(":", 1)[-1].lower().startswith(ref_low.lstrip("#"))
    ]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise SystemExit(f"未找到会话: {ref}")
    print("会话引用不唯一，请使用完整 id：")
    for sid in matches:
        print(f"  {sid}  ({session_label(sid)})")
    raise SystemExit(2)


def _print_sessions(rows: list[dict], live: dict | None = None) -> None:
    if not rows:
        print("（暂无会话）")
        return
    live = live or {}
    print(f"{'会话':<14} {'状态':<6} {'消息':>6} {'待处理':>6}  {'最后活动':<19} 最后消息")
    print("-" * 110)
    for r in rows:
        st = live.get(r["id"], {})
        print(
            f"{session_label(r['id']):<14} {st.get('state', 'offline'):<6} "
            f"{r.get('message_count') or 0:>6} {r.get('waiting_count') or 0:>6}  "
            f"{(r.get('last_ts') or r.get('updated_at') or '—'):<19} "
            f"{_clip(r.get('last_message'))}"
        )


def _llm_for_cli(cfg: Config):
    """写入记忆的取代判定要用 LLM；配置不全时退回直写（看记忆、删记忆这些不需要它）。"""
    try:
        from ggbot.llm.llm import LLMClient

        return LLMClient(cfg)
    except Exception as e:  # noqa: BLE001
        print(f"（{e}；写入记忆将不做取代判定）")
        return None