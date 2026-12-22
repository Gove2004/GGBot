"""邮件工具回归：白名单、非法收件人、附件目录/黑名单/后缀、数量与大小上限、SMTP 桩。"""

import asyncio
import atexit
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from tool.email import email as email_mod  # noqa: E402
from tool.email.email import SendEmail  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ggbot_email_tool_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


TEMP = TMP / "temp"
TEMP.mkdir(parents=True)
(TEMP / "logs").mkdir()

BASE_CFG = {
    "enabled": True,
    "smtp_server": "smtp.example.com",
    "smtp_port": 465,
    "use_ssl": True,
    "sender_email": "bot@example.com",
    "auth_code": "secret",
    "default_to": ["owner@example.com"],
    "allowed_recipients": ["owner@example.com", "friend@example.com"],
    "max_attachments": 3,
    "max_attachment_mb": 10,
}


def make_tool(cfg=None):
    cfg_data = dict(BASE_CFG)
    if cfg:
        cfg_data.update(cfg)
    rt = SimpleNamespace(
        cfg=SimpleNamespace(temp_dir=TEMP),
        load_config=lambda name, defaults: dict(cfg_data),
    )
    return SendEmail(rt)


SENT = []


class DummySMTP:
    def __init__(self, server, port, timeout=None):
        self.server = server
        self.port = port
        self.logged = None
        self.sent = None
        self.quit_called = False

    def login(self, user, code):
        self.logged = (user, code)

    def sendmail(self, sender, to, raw):
        self.sent = (sender, list(to), raw)
        SENT.append(self)

    def quit(self):
        self.quit_called = True


async def main():
    tool = make_tool()
    check("enabled_with_credentials", tool.is_enabled(), True)
    check("disabled_without_code", make_tool({"auth_code": ""}).is_enabled(), False)
    check("disabled_without_sender", make_tool({"sender_email": ""}).is_enabled(), False)

    r = await tool.run({"subject": "hi", "body": "hello", "to": ["bad@example.com"]}, {})
    check("recipient_not_in_whitelist", (r["ok"], "不在白名单" in r["error"]), (False, True))

    r = await tool.run({"subject": "", "body": "hello"}, {})
    check("empty_subject_rejected", (r["ok"], "subject" in r["error"]), (False, True))
    r = await tool.run({"subject": "s", "body": "   "}, {})
    check("empty_body_rejected", (r["ok"], "body" in r["error"]), (False, True))
    r = await tool.run({"subject": "x" * 201, "body": "hi"}, {})
    check("subject_too_long", (r["ok"], "主题过长" in r["error"]), (False, True))

    # 白名单里有格式不合法的地址：也要拦下
    bad_tool = make_tool({"allowed_recipients": ["not-an-email"], "default_to": []})
    r = await bad_tool.run({"subject": "s", "body": "b", "to": ["not-an-email"]}, {})
    check("invalid_email_format", (r["ok"], "格式不合法" in r["error"]), (False, True))

    # 未配置白名单且无 default_to：直接拒绝
    naked_tool = make_tool({"allowed_recipients": [], "default_to": []})
    r = await naked_tool.run({"subject": "s", "body": "b", "to": ["a@b.com"]}, {})
    check("no_whitelist_or_default", (r["ok"], "未配置收件人白名单" in r["error"]), (False, True))

    # ---------- 附件安全 ----------
    secret = TMP / "secret.txt"
    secret.write_text("top secret", encoding="utf-8")
    r = await tool.run({"subject": "s", "body": "b", "attachments": [str(secret)]}, {})
    check("attachment_outside_temp_abs", (r["ok"], "只能使用 temp" in r["error"]), (False, True))
    r = await tool.run({"subject": "s", "body": "b", "attachments": ["../secret.txt"]}, {})
    check("attachment_traversal_relative", (r["ok"], "只能使用 temp" in r["error"]), (False, True))

    (TEMP / "config.json").write_text("{}", encoding="utf-8")
    r = await tool.run({"subject": "s", "body": "b", "attachments": ["config.json"]}, {})
    check("attachment_blocked_name", (r["ok"], "禁止发送" in r["error"]), (False, True))

    (TEMP / "evil.sh").write_text("echo x", encoding="utf-8")
    r = await tool.run({"subject": "s", "body": "b", "attachments": ["evil.sh"]}, {})
    check("attachment_blocked_suffix", (r["ok"], "禁止发送" in r["error"]), (False, True))

    (TEMP / "logs" / "x.txt").write_text("log", encoding="utf-8")
    r = await tool.run({"subject": "s", "body": "b", "attachments": ["logs/x.txt"]}, {})
    check("attachment_blocked_logs_dir", (r["ok"], "禁止发送" in r["error"]), (False, True))

    r = await tool.run({"subject": "s", "body": "b", "attachments": ["missing.txt"]}, {})
    check("attachment_missing", (r["ok"], "附件不存在" in r["error"]), (False, True))

    one = TEMP / "one.txt"
    two = TEMP / "two.txt"
    one.write_text("one", encoding="utf-8")
    two.write_text("two", encoding="utf-8")
    small_tool = make_tool({"max_attachments": 1})
    r = await small_tool.run({"subject": "s", "body": "b",
                              "attachments": [str(one), str(two)]}, {})
    check("attachment_count_limit", (r["ok"], "附件过多" in r["error"]), (False, True))

    big = TEMP / "big.bin"
    big.write_bytes(b"x" * 2048)
    size_tool = make_tool({"max_attachment_mb": 0.001})
    r = await size_tool.run({"subject": "s", "body": "b", "attachments": [str(big)]}, {})
    check("attachment_size_limit", (r["ok"], "附件过大" in r["error"]), (False, True))

    # ---------- 正常发送（SMTP 桩） ----------
    orig_ssl = email_mod.smtplib.SMTP_SSL
    orig_plain = email_mod.smtplib.SMTP
    email_mod.smtplib.SMTP_SSL = DummySMTP
    email_mod.smtplib.SMTP = DummySMTP
    SENT.clear()
    try:
        r = await tool.run({"subject": "周报", "body": "<b>一切正常</b>", "html": True,
                            "attachments": ["one.txt"]}, {})
        check("send_ok", (r.get("ok"), r.get("sent_to"), r.get("attachments")),
              (True, ["owner@example.com"], 1))
        check("smtp_called_once", len(SENT), 1)
        smtp = SENT[0]
        check("smtp_login", smtp.logged, ("bot@example.com", "secret"))
        sender, to, raw = smtp.sent
        check("smtp_sender_recipients", (sender, to), ("bot@example.com", ["owner@example.com"]))
        check("smtp_html_content", "text/html" in raw, True)
        check("smtp_attachment_included", "one.txt" in raw and "application/octet-stream" in raw, True)
        check("smtp_quit_called", smtp.quit_called, True)

        # 未传 to 时用 default_to；显式传白名单内多人
        r = await tool.run({"subject": "s", "body": "b"}, {})
        check("default_to_used", (r.get("ok"), r.get("sent_to")),
              (True, ["owner@example.com"]))
        r = await tool.run({"subject": "s", "body": "b",
                            "to": ["owner@example.com", "friend@example.com"]}, {})
        check("multiple_allowed", (r.get("ok"), len(r.get("sent_to") or [])), (True, 2))

        # SMTP 抛错：返回失败不抛出，quit 仍被尝试
        class BoomSMTP(DummySMTP):
            def sendmail(self, sender, to, raw):
                raise RuntimeError("SMTP rejected")

        email_mod.smtplib.SMTP_SSL = BoomSMTP
        r = await tool.run({"subject": "s", "body": "b"}, {})
        check("smtp_error_wrapped", (r.get("ok"), "邮件发送失败" in r.get("error", "")), (False, True))
        check("smtp_error_quit_attempted", SENT[-1].quit_called, True)
    finally:
        email_mod.smtplib.SMTP_SSL = orig_ssl
        email_mod.smtplib.SMTP = orig_plain


asyncio.run(main())
print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)