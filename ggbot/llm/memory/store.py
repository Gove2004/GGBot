"""MemoryStore 装配：把检索、写入、合并、队列、面板几个协作面组合成一个门面。"""

from __future__ import annotations

import logging
import threading

from ggbot.llm.providers import build_embedding_provider

from .merge import MergeMixin
from .panel import PanelMixin
from .queue import QueueMixin
from .retrieval import RetrievalMixin
from .write import WriteMixin

logger = logging.getLogger("ggbot.memory")


class _MemoryBase:
    """状态与配置读取；各 mixin 共享 self.storage / self.llm / self.enabled。"""

    def __init__(self, cfg, storage, llm=None, embedding=None):
        self.cfg = cfg
        self.storage = storage
        self.llm = llm
        self._embedding = embedding or build_embedding_provider(cfg.embedding)
        self.model = self._embedding.model
        self.base_url = self._embedding.base_url
        self.batch_size = self._embedding.batch_size
        self.enabled = self._embedding.enabled
        self.client = self._embedding.client
        # 取代判定累计触发次数：只作观测（日志里报频次），不参与任何门控
        self._reconcile_runs = 0
        # 队列处理串行锁：web/CLI/后台线程同时调 run_due 也只处理一条
        self._work_lock = threading.Lock()
        self._worker_stop = threading.Event()
        self._worker_thread: threading.Thread | None = None
        # 进程内向量矩阵缓存：storage 的 memory_revision 变了才重建（见 _memory_snapshot）
        self._vec_lock = threading.Lock()
        self._vec_rev = -1
        self._vec_rows: list[dict] = []
        self._vec_ids: list[str] = []
        self._vec_mat = None
        self._vec_pos: dict[str, int] = {}
        if not self.enabled:
            logger.info("embedding 未启用，长期记忆使用关键词检索")

    @property
    def m(self) -> dict:
        """取代判定的参数，每次现读（面板改完不用重启）。"""
        return self.cfg.memory


class MemoryStore(
    RetrievalMixin, WriteMixin, MergeMixin, QueueMixin, PanelMixin, _MemoryBase
):
    """长期记忆门面：结构化写入 + 向量检索 + 取代判定 + 限速队列与 LLM 合并。

    对外只暴露这一只门面；内部按职责拆在 retrieval/write/merge/queue/panel 五个 mixin，
    纯规则在 rules.py，不依赖存储与网络。
    """