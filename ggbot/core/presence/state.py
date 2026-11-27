"""在线作息：单会话的在线/离线倒计时与续期。

这一层只有时间，没有消息：什么时候上线、这一轮能在线多久、回了一句话之后延到什么时候。
读积压、聚合批次、发回复都不在这里，由入站编排拿这里的结论去驱动。
时长就是配置里那个数，不做随机浮动：抖动看不出区别，只会让倒计时没法对表。
"""

from __future__ import annotations

import time
from collections.abc import Callable


class SessionState:
    """一个会话的作息。

    离线：倒计时到点上线；在线：倒计时结束下线。每真发出去一条消息续期一次
    （默认 30s，本轮累计封顶 renew_max_sec）。向模型发请求只保命不续期，见 keep_alive()。
    """

    def __init__(self, sid: str, label: str, settings: Callable[[], dict]) -> None:
        self.sid = sid
        self.label = label
        self._settings = settings  # 现读 cfg.presence：面板改完下一轮就生效，不重启进程
        self.state = "offline"
        self.reason = "initial"
        self.activity = 0  # 本在线周期收到的消息数：决定上下线日志等级与下线小结
        self.renew_used = 0.0  # 本轮已经续掉多少秒（renew_max_sec 封的是这个累计值）
        self.last_active = time.monotonic()
        self.online_deadline = 0.0
        self.next_online = self.last_active + self.offline_span()

    @property
    def p(self) -> dict:
        return self._settings()

    @property
    def is_online(self) -> bool:
        return self.state == "online"

    def online_span(self) -> float:
        """本次在线时长：就是 online_duration_sec（下限 5s，防配置写出 0）。"""
        return max(5.0, float(self.p.get("online_duration_sec", 60)))

    def offline_span(self) -> float:
        """本次离线时长：就是 offline_interval_sec（下限 10s）。"""
        return max(10.0, float(self.p.get("offline_interval_sec", 600)))

    def touch(self) -> None:
        self.last_active = time.monotonic()

    def go_online(self, reason: str) -> float | None:
        """切到在线，返回本次在线时长（秒）；本来就在线则返回 None，什么都不改。"""
        if self.is_online:
            return None
        self.state = "online"
        self.reason = reason
        span = self.online_span()
        self.online_deadline = time.monotonic() + span
        self.touch()
        self.activity = 0
        return span

    def go_offline(self, reason: str) -> float | None:
        """切到离线，返回本次离线时长（秒）；本来就离线则返回 None。

        抖动窗口里还没发出去的批次由入站编排负责清掉，这里只挪时间。
        """
        if not self.is_online:
            return None
        self.state = "offline"
        self.reason = reason
        wait = self.offline_span()
        self.next_online = time.monotonic() + wait
        return wait

    def renew(self) -> None:
        """真发出去一条消息：在线时长续期，本轮累计不超 renew_max_sec。

        续期挂在「发出去」这个动作上，不是挂在一轮结束：一轮里发三条就是三次火热，
        而一轮只发一条也和过去一样。离线时什么都不做——倒计时读的是 next_online，
        这时候加 online_deadline 只会把 reason 写成一个没发生的续期。
        """
        if not self.is_online or not self.p.get("renew_on_reply", True):
            return
        cap = max(0.0, float(self.p.get("renew_max_sec", 600)))
        if cap and self.renew_used >= cap:
            return
        inc = max(0.0, float(self.p.get("renew_per_reply_sec", 30)))
        if cap:
            inc = min(inc, cap - self.renew_used)
        self.renew_used += inc
        self.online_deadline = max(self.online_deadline, time.monotonic()) + inc
        self.reason = "reply-renew"
        self.touch()

    def keep_alive(self) -> None:
        """又要问一次模型：本轮还在进行，别在等回复的这几秒把会话判成离线。

        这不是续期——请求发出去不代表一会儿会说话（模型可以选择沉默），所以只把倒计时
        抬到「至少还有一份在线时长」，不累加；本轮真发出去的话由 renew() 另外计时。
        """
        if not self.is_online:
            return
        self.online_deadline = max(self.online_deadline,
                                   time.monotonic() + self.online_span())

    def on_message(self) -> None:
        """在线时又有人说话：把在线倒计时抬到「至少再安静一个在线时长才下线」。

        续期挂在「自己发出去」上只保证她说话时在场；但热闹群里她可能选择性沉默，
        若只靠 renew 就会聊到一半消失、十分钟后又冒出来。有人接话就续、真安静满
        一个在线时长才走，才像一个人留在群里。离线时不动（倒计时读 next_online）。
        """
        if not self.is_online or not self.p.get("activity_extends_online", True):
            return
        self.online_deadline = max(self.online_deadline,
                                   time.monotonic() + self.online_span())
        self.touch()

    def begin_round(self) -> None:
        """开新一轮：本轮的累计续期从零算起。"""
        self.renew_used = 0.0

    def hurry_online(self, within_sec: float) -> None:
        """把上线倒计时压到 within_sec 之内（替它主动说完话，接下来得尽快在场）。"""
        self.next_online = min(self.next_online, time.monotonic() + within_sec)

    def expired(self, now: float) -> bool:
        """当前状态的倒计时是否已走完（tick 用它决定该上线还是该下线）。"""
        return (self.online_deadline if self.is_online else self.next_online) <= now

    def countdown(self, now: float) -> tuple[str, float]:
        """面板展示用的下一个事件与剩余秒数。"""
        if self.is_online:
            return "离线倒计时", max(0.0, self.online_deadline - now)
        return "上线倒计时", max(0.0, self.next_online - now)
