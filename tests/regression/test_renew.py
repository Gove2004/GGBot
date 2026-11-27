"""续期时机：真发出去一条才正式续期（本轮累计封顶），向模型发请求只保命不累加。

作息这一层只有时间，没有消息，所以直接测 SessionState；
两个记账点挂在出站 ctx 上，由 outbox 的 note_sent / note_request 各叫一声。
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.outbox import note_request, note_sent
from ggbot.core.presence.state import SessionState


def online_state(**presence) -> SessionState:
    p = {"online_duration_sec": 60, "offline_interval_sec": 600, **presence}
    st = SessionState("group:g_test", "群聊 g_test", lambda: p)
    st.state = "online"
    st.online_deadline = time.monotonic()
    return st


def offline_state(**presence) -> SessionState:
    st = online_state(**presence)
    st.state = "offline"
    return st


def main():
    # 1) 一轮里连发四条：每条都只加固定的 30s，不越回越多
    st = online_state()
    incs = []
    for _ in range(4):
        before = st.online_deadline
        st.renew()
        incs.append(st.online_deadline - before)
    # 起步那一刻倒计时已过期几微秒，第一条的差里掺了这点零头，容差放到 50ms
    assert all(abs(i - 30.0) < 0.05 for i in incs), incs
    assert st.reason == "reply-renew", st.reason
    # renew_used 记的是续掉的秒数；倒计时差里还掺了起步那一刻已过期的一毫秒，只对总量
    assert abs(st.renew_used - sum(incs)) < 1.0, (st.renew_used, incs)

    # 2) 封顶封的是本轮累计：每次 40s、上限 100s → 满打满算只续掉 100s
    st2 = online_state(renew_per_reply_sec=40, renew_max_sec=100)
    for _ in range(10):
        st2.renew()
    assert abs(st2.renew_used - 100.0) < 1e-6, st2.renew_used
    before = st2.online_deadline
    st2.renew()  # 预算用尽：这一轮再发也不续
    assert st2.online_deadline == before, st2.online_deadline

    # 3) 新一轮从零算起
    st2.begin_round()
    before = st2.online_deadline
    st2.renew()
    assert abs((st2.online_deadline - before) - 40.0) < 1e-6, st2.online_deadline - before

    # 4) 离线时续期什么都不做：倒计时读的是 next_online，不该被写成 reply-renew
    st3 = offline_state()
    before = st3.online_deadline
    st3.renew()
    assert st3.online_deadline == before and st3.reason != "reply-renew", st3.reason

    # 5) 开关关掉：续期不动，但保命照旧（发请求不是「说过话」，不受这个开关管）
    st4 = online_state(renew_on_reply=False)
    before = st4.online_deadline
    st4.renew()
    assert st4.online_deadline == before and st4.reason != "reply-renew", st4.reason
    st4.keep_alive()
    assert st4.online_deadline > before, st4.online_deadline

    # 6) 保命不累加：连问五次模型，倒计时始终只是「还有一份在线时长」
    st5 = online_state()
    for _ in range(5):
        st5.keep_alive()
    left = st5.online_deadline - time.monotonic()
    assert 59.0 <= left <= 60.5, left
    assert st5.renew_used == 0.0, st5.renew_used
    assert st5.reason != "reply-renew", st5.reason

    # 7) 保命只抬不压：续期已经把倒计时推得更远时，发请求不许往回收
    st6 = online_state()
    st6.online_deadline = time.monotonic() + 600
    st6.keep_alive()
    assert st6.online_deadline > time.monotonic() + 590, st6.online_deadline

    # 8) 离线时发请求也不动
    st7 = offline_state()
    before = st7.online_deadline
    st7.keep_alive()
    assert st7.online_deadline == before, st7.online_deadline

    # 9) 发送与请求两个记账点：挂在 ctx 上的钩子各叫一声，口径只有一份
    calls = []
    ctx = {"on_sent": lambda: calls.append("sent"), "on_request": lambda: calls.append("ask")}
    note_request(ctx)
    assert ctx.get("sent_any") is None, ctx  # 光发请求不算说过话
    note_sent(ctx)
    note_sent(ctx)
    assert calls == ["ask", "sent", "sent"], calls
    assert ctx["sent_any"] is True, ctx
    plain = {}
    note_sent(plain)  # 没挂钩子（面板代发等）也要能记账
    note_request(plain)
    assert plain == {"sent_any": True}, plain

    print("[PASS] renew  发消息正式续期（本轮累计封顶）、发请求只保命不累加")
    print("ALL PASS")


if __name__ == "__main__":
    main()
