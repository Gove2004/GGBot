"""GGBot 入口：组装并启动 QQ 网关、Presence 状态机、Web 面板。

直接运行：
    .venv\\Scripts\\python main.py            # 正常启动
    .venv\\Scripts\\python main.py --reset-chat   # 清理聊天数据（旧污染/翻旧账来源），再正常启动

全部行为由 db/config.json 驱动（web.enable 控制 Web 面板开关）。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
import time
from pathlib import Path

import botpy

from ggbot import __version__
from ggbot.core.config import Config, retention_policy
from ggbot.core.presence import PresenceManager
from ggbot.core.storage import Storage
from tool import ToolExecutor
from ggbot.llm.llm import LLMClient
from ggbot.llm.memory import MemoryStore
from ggbot.qq.bot import QQBot
from ggbot.qq.onboard import QrOnboardService
from ggbot.util.logging_setup import setup_logging

ROOT_DIR = Path(__file__).resolve().parent
BOT_RETRY_SEC = 15.0
RETENTION_SWEEP_SEC = 3600.0  # 保留策略复查周期：与 temp 清理同为每小时一次
DB_BACKUP_KEEP = 5  # 重置前自动备份保留最近 N 份，老快照按时间轮换删除


def _qq_credentials(cfg: Config) -> tuple[str, str] | None:
    """从配置取可用凭据；模板占位符 / 空值视为未绑定，不拿它去连网关。"""
    q = cfg.qq
    appid = str(q.get("appid") or "").strip()
    secret = str(q.get("secret") or "").strip()
    if not appid or not secret or appid == "0":
        return None
    if not (appid.isascii() and appid.isalnum()):
        return None
    if any(c.isspace() or ord(c) < 32 for c in secret):
        return None
    return appid, secret


def _rel(p: Path | str) -> str:
    """项目内路径显示为相对路径，便于日志阅读。"""
    try:
        return Path(p).resolve().relative_to(ROOT_DIR).as_posix()
    except ValueError:
        return str(p)


def _pid_alive(pid: int) -> bool:
    """跨平台探测进程是否存活（不借用 psutil）。

    Windows 走 OpenProcess；其余平台用 `os.kill(pid, 0)`。
    注意不能把 `os.kill(pid, 0)` 用到 Windows：那里的 os.kill 对非控制信号是
    TerminateProcess，探测会直接把目标进程杀掉。
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            try:
                code = wintypes.DWORD(0)
                # 进程退出后对象还在（别的进程仍持有句柄），OpenProcess 照样成功；
                # 必须看退出码才知道它是不是真的还在跑。
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # 进程存在，只是不属于当前用户
        return True
    except OSError:
        return False
    return True


def _acquire_singleton(lock_path: Path) -> None:
    """单实例锁：同一台机器只允许一个 bot 进程（防重复启动导致双写 db/双连网关）。"""
    if lock_path.exists():
        try:
            old = int(lock_path.read_text(encoding="utf-8").strip())
        except (ValueError, OSError):
            old = 0
        if old and _pid_alive(old):
            print(f"[GGBot] 已有实例运行（pid={old}），请先停止它再启动。")
            sys.exit(2)
        try:
            lock_path.unlink()
        except OSError:
            pass
    lock_path.write_text(str(os.getpid()), encoding="utf-8")


def _backup_db(db_path: Path) -> Path | None:
    """重置前用 SQLite 在线备份 API 生成快照（包含 WAL 中的最新数据）。"""
    import sqlite3
    import time as _time

    if not Path(db_path).exists():
        return None
    bak = Path(db_path).with_name(f"{Path(db_path).name}.bak-{_time.strftime('%Y%m%d_%H%M%S')}")
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(bak)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    # 参照迁移备份轮换：只留最近 DB_BACKUP_KEEP 份，旧的 .bak-* 删掉，免得重置多次后占满磁盘
    olds = sorted(Path(db_path).parent.glob(f"{Path(db_path).name}.bak-*"))
    for stale in olds[:-DB_BACKUP_KEEP]:
        try:
            stale.unlink()
        except OSError:
            pass
    return bak


def _wipe_db(db_path: Path) -> None:
    """删除数据库及 WAL/SHM（调用前需保证没有其他进程在使用）。"""
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        try:
            p.unlink()
        except FileNotFoundError:
            pass


async def _cancel_and_wait(task: asyncio.Task | None) -> None:
    """取消后台任务并等它真正结束，再关存储/停 worker。

    只 cancel 不 await 的话，被取消的协程可能还停在 to_thread 的 SQLite 调用里，
    紧接着 storage.close() 就会撞上 closed database。
    """
    if task is None:
        return
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


async def _run_bot(state: dict, creds: tuple[str, str], instance: QQBot, log) -> None:
    """跑一个 QQBot 网关连接；正常/异常结束时放开 supervisor 的延迟重试。"""
    try:
        await instance.start(*creds)
        log.warning("QQ 网关连接已结束 AppID=%s…", creds[0][:4])
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("QQ 网关连接失败 AppID=%s…: %s", creds[0][:4], e)
    if state["applied"] == creds:
        state["applied"] = None
        state["failed"] = creds
        state["retry_at"] = time.monotonic() + BOT_RETRY_SEC


async def _bot_supervisor(cfg: Config, intents, executor, presence, storage, log) -> None:
    """监听配置里的 QQ 凭据：首启可无凭据先挂面板，扫码写配置后进程内热启动/换绑。"""
    initial = QQBot(cfg, presence=presence, intents=intents, storage=storage)
    state: dict = {"bot": initial, "task": None, "applied": None,
                   "failed": None, "retry_at": 0.0}
    try:
        while True:
            creds = _qq_credentials(cfg)
            ready_to_try = not (state["failed"] == creds and time.monotonic() < state["retry_at"])
            if creds and creds != state["applied"] and ready_to_try:
                old_task, state["task"] = state["task"], None
                if old_task is not None and not old_task.done():
                    old_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await old_task
                old_bot, state["bot"] = state["bot"], None
                if old_bot is not None:
                    with contextlib.suppress(Exception):
                        await old_bot.close()
                new_bot = QQBot(cfg, presence=presence, intents=intents, storage=storage)
                new_bot.presence = presence
                state["bot"] = new_bot
                executor.rt.bot = new_bot
                executor.outbound.bot = new_bot
                presence.bot = new_bot
                state["applied"] = creds
                state["failed"] = None
                state["task"] = asyncio.create_task(_run_bot(state, creds, new_bot, log))
                log.info("QQ 网关连接中 AppID=%s…", creds[0][:4])
            await asyncio.sleep(1.0)
    finally:
        task = state["task"]
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        current = state["bot"]
        if current is not None:
            with contextlib.suppress(Exception):
                await current.close()


async def main(cfg: Config | None = None) -> None:
    cfg = cfg or Config()
    lock_path = Path(cfg.db_path).parent / ".bot.lock"
    _acquire_singleton(lock_path)
    log_level = getattr(cfg, "_log_level", None) or (cfg.web_cfg or {}).get("log_level", "DEBUG")
    setup_logging(cfg.log_file, log_level)
    log = logging.getLogger("ggbot.main")
    log.info("GGBot v%s 启动", __version__)
    log.info("日志就绪: %s (level=%s)", _rel(cfg.log_file), log_level)

    if getattr(cfg, "_reset_db", False):
        bak = _backup_db(Path(cfg.db_path))
        _wipe_db(Path(cfg.db_path))
        log.info("数据库已重置（聊天/记忆全部清空）%s",
                 f"，备份: {_rel(bak)}" if bak else "，原库不存在")

    storage = Storage(cfg.db_path)
    log.info("存储就绪: %s", _rel(cfg.db_path))

    if getattr(cfg, "_reset_chat", False):
        n = storage.reset_chat_data()
        log.info("聊天数据已清理: messages=%d sessions=%d（记忆保留）", n["messages"], n["sessions"])

    # 保留策略不再只在启动/归档时顺带跑：独立周期任务，archive_enabled=false 也照常清理
    async def _retention_loop():
        while True:
            try:
                trimmed = await asyncio.to_thread(storage.trim_messages, **retention_policy(cfg))
                if trimmed:
                    log.info("消息保留策略清理 %d 条（已归档、非待处理）", trimmed)
            except Exception as e:  # noqa: BLE001 - 周期任务失败不退出，下一拍再试
                log.warning("消息保留策略清理失败: %s", e)
            await asyncio.sleep(RETENTION_SWEEP_SEC)

    retention_task = asyncio.create_task(_retention_loop())

    from ggbot.llm.models import ModelSet

    models = ModelSet.from_config(cfg)
    llm = LLMClient(cfg, models=models)
    memory = MemoryStore(cfg, storage, llm, embedding=models.embedding)
    if memory.enabled:
        log.info("记忆就绪: %s @ %s", memory.model, memory.base_url)
    else:
        log.info("记忆就绪: 关键词模式（未配置 embedding，可用 embedding.enabled 开启向量检索）")

    log.info("LLM 就绪: %s @ %s", cfg.model, cfg.llm.get("base_url"))
    if models.aux is not None:
        log.info("辅助模型就绪: %s（记忆提炼/合并）", models.aux.model)
    vision = cfg.vision
    if vision["enabled"]:
        log.info("识图就绪: %s @ %s", vision["model"], vision["base_url"])
    else:
        log.info("识图未启用: 图片只保留 [图片] 占位（检查 models.vision 配置）")

    intents = botpy.Intents(public_messages=True, public_guild_messages=True, message_audit=True)
    boot_bot = QQBot(cfg, presence=None, intents=intents, storage=storage)
    executor = ToolExecutor(cfg, storage, memory, boot_bot)
    presence = PresenceManager(cfg, storage, llm, executor, boot_bot, memory)
    boot_bot.presence = presence
    if not _qq_credentials(cfg):
        log.warning("QQ 凭据未配置：先启动 Web 面板，在「设置 → QQ 绑定」扫码绑定后自动连接网关")

    await presence.start()

    # 开机启动记忆限速队列：先扫一遍相似合并入队，此后每 60 秒最多处理一条（写入或合并）
    memory.start_worker()

    from ggbot.core.schedule import Schedules

    # 日程的真相在 schedules 表里，这里只是把巡检循环跑起来：重启后错过的按宽限处置
    schedules = Schedules(executor.rt, presence.run_schedule)
    schedule_scan = asyncio.create_task(schedules.run())

    async def _temp_cleanup_loop():
        """temp 目录过期文件清理（storage.temp_ttl_hours，默认 24h），每小时巡检一次。"""
        while True:
            try:
                current = presence.bot
                if current is not None:
                    current.cleanup_temp()
            except Exception as e:  # noqa: BLE001
                log.warning("Temp 清理失败: %s", e)
            await asyncio.sleep(3600)

    cleanup_task = asyncio.create_task(_temp_cleanup_loop())

    onboard = QrOnboardService(cfg)
    web_task = None
    if (cfg.web_cfg or {}).get("enable", True):
        from ggbot.web import start_web

        web_task = asyncio.create_task(start_web(cfg, storage, memory, presence, onboard=onboard))

    try:
        await _bot_supervisor(cfg, intents, executor, presence, storage, log)
    finally:
        await presence.stop()
        for task in (schedule_scan, cleanup_task, retention_task, web_task):
            await _cancel_and_wait(task)
        memory.stop_worker()
        storage.close()
        try:
            lock_path.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="GGBot")
    parser.add_argument("--reset-chat", action="store_true",
                        help="清理 messages/sessions 聊天数据（保留记忆）后启动")
    parser.add_argument("--reset-db", action="store_true",
                        help="备份后删除整个数据库（聊天/记忆全部清空）再启动")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default=None,
                        help="覆盖 config web.log_level（start 脚本默认 DEBUG）")
    args = parser.parse_args()

    async def _run() -> None:
        cfg = Config()
        cfg._reset_chat = args.reset_chat
        cfg._reset_db = args.reset_db
        cfg._log_level = args.log_level
        await main(cfg)

    try:
        asyncio.run(_run())
    except RuntimeError as exc:
        print(f"[GGBot] 启动失败: {exc}")
        sys.exit(1)
