"""按域拆分的 DAO mixin：组合入口在 ggbot/core/storage.py。

每个 mixin 只管一类表，方法里用的 self._conn() / self._lock 由组合后的
Storage 基类提供（连接管理只在 storage.py 一处，fd 回归探针打在那里）。
共享常量与 helpers 从 storage_meta 取，避免与 storage.py 循环 import。
"""

from ggbot.core.storage_dao.sessions import SessionDAO
from ggbot.core.storage_dao.messages import MessageDAO
from ggbot.core.storage_dao.sends import SendDAO
from ggbot.core.storage_dao.actors import ActorDAO
from ggbot.core.storage_dao.tasks import TaskDAO
from ggbot.core.storage_dao.schedules import ScheduleDAO, schedule_msg_id
from ggbot.core.storage_dao.memories import MemoryDAO
from ggbot.core.storage_dao.life import LifeDAO

__all__ = ["SessionDAO", "MessageDAO", "SendDAO", "ActorDAO", "TaskDAO",
           "ScheduleDAO", "schedule_msg_id", "MemoryDAO", "LifeDAO"]