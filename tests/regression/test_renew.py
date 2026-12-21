"""在线窗口续期：每完成一场会话回复抬一次倒计时，单次在线封顶 online_max_min。

窗口模型不再有逐会话的「每条消息续期 / 发请求保命」两套记账：续期只发生在编排层
收到 SENT 之后（window._extend），从窗口起点算总上限。发送/请求两个记账点仍挂在
出站 ctx 上（outbox.note_sent / note_request），供执行器标记 sent_any。
"""
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.outbox import note_request, note_sent
from ggbot.core.presence.window import WindowOrchestrator


def make_window(**presence) -> WindowOrchestrator:
    p = {"wake_interval_min": 60, "online_window_min": 1,
         "online_extend_per_turn_min": 1, "online_max_min": 60, **presence}
    cfg = SimpleNamespace(presence=p, reply={}, backlog={}, life={"enabled": False})
    return WindowOrchestrator(cfg, None, None, None)


def main():
    # 1) 开窗后每完成一场回复抬 60s（online_extend_per_turn_min=1）
    win = make_window()
    asyncio.run(win.open("scheduled"))
    assert win.window_online
    base = win._deadline
    incs = []
    for _ in range(4):
        before = win._deadline
        win._extend()
        incs.append(win._deadline - before)
    assert all(abs(i - 60.0) < 0.05 for i in incs), incs
    assert win._deadline > base

    # 2) 封顶封的是「窗口起点 + online_max_min」：上限 2 分钟，续再多也只到起点 +120s
    win2 = make_window(online_window_min=1, online_max_min=2)
    asyncio.run(win2.open("scheduled"))
    cap = win2._started + 120
    for _ in range(10):
        win2._extend()
    assert abs(win2._deadline - cap) < 0.05, (win2._deadline, cap)
    before = win2._deadline
    win2._extend()  # 已到上限：再续也不动
    assert abs(win2._deadline - before) < 0.05, win2._deadline

    # 3) 续期只抬不压：倒计时已经更远时，_extend 不会往回收
    win3 = make_window()
    asyncio.run(win3.open("scheduled"))
    win3._deadline = time.monotonic() + 600
    win3._extend()
    assert win3._deadline > time.monotonic() + 590, win3._deadline

    # 4) 发送与请求两个记账点：挂在 ctx 上的钩子各叫一声，口径只有一份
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

    print("[PASS] renew  窗口每场回复续期、单次在线封顶；发送/请求记账点口径一份")
    print("ALL PASS")


if __name__ == "__main__":
    main()