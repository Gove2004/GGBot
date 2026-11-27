"""联网工具离线回归：解析、正文提取、SSRF、截断、read 直出正文、urls 批量抓取、元宝搜索参数与错误码、每日配额（本地临时）。"""

import asyncio
import io
import json
import sys
import tempfile
import types
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tool.web import web
from tool.web import _browser, _fetch, _search, _ssrf


class FakeResp:
    def __init__(self, body: bytes, ctype="text/html; charset=utf-8", url="https://example.com/page"):
        self._body = body
        self.headers = {"Content-Type": ctype}
        self._url = url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def geturl(self):
        return self._url


class FakeRt:
    """够用就行：Tool.config 走 rt.load_config，配额计数走 rt.data_dir。"""

    def __init__(self, cfg, data_dir=None):
        self.cfg = cfg
        self._data_dir = data_dir

    def load_config(self, key, default):
        return self.cfg

    def data_dir(self, name):
        if self._data_dir is None:
            self._data_dir = Path(tempfile.mkdtemp(prefix="ggbot-web-test-"))
        return self._data_dir


def resp(*pages, **extra):
    """元宝的真实形状：整体包在 Response 里，Pages 每条又是一段 JSON 字符串。"""
    body = {"RequestId": "req-1", "Pages": [json.dumps(p, ensure_ascii=False) for p in pages]}
    body.update(extra)
    return {"Response": body}


def test_extract():
    page = """<html><head><title>测试 页面</title><style>.x{color:red}</style></head>
    <body><script>alert('x')</script><h1>标题</h1><p>第一段&nbsp;文字</p>
    <div>第二段<br/>换行</div></body></html>"""
    title, text = web._extract_html(page)
    assert title == "测试 页面", title
    assert "alert" not in text and "color:red" not in text
    assert "第一段 文字" in text and "第二段" in text, text
    print("[PASS] html_extract")


def test_decode():
    raw = '<meta charset="gbk"><p>中文</p>'.encode("gbk")
    text = web._decode(raw, "text/html")
    assert "中文" in text, text
    print("[PASS] charset_sniff")


def test_yuanbao_rows():
    """Pages 里的 JSON 字符串 → 行：标题/摘录去实体转义，date 归一，缺字段就不给。"""
    body = resp(
        {"title": "A &amp; B", "url": "https://a.example/1", "passage": "正文级摘录",
         "date": "2026-09-29 00:00:00", "site": "A站"},
        {"title": "C", "url": "https://b.example/2", "content": "没有 passage 就用 content"},
        {"title": "无链接", "url": "  ", "passage": "丢掉"},
        "解不出的一条",
    )
    calls = []

    def fake_post(url, payload, headers, timeout):
        calls.append((url, payload, headers, timeout))
        return body

    with mock.patch.object(_search, "_post_json", fake_post):
        rows = web._search("q", 3, {"api_key": "sk-test", "mode": 2, "timeout_sec": 15})
    assert rows[0] == {"title": "A & B", "url": "https://a.example/1", "snippet": "正文级摘录",
                       "published": "2026-09-29", "site": "A站"}, rows[0]
    assert rows[1] == {"title": "C", "url": "https://b.example/2", "snippet": "没有 passage 就用 content"}, rows[1]
    assert len(rows) == 2, rows
    assert calls[0][0] == "https://api.wsa.cloud.tencent.com/SearchPro", calls[0]
    assert calls[0][1] == {"Query": "q", "Cnt": 10, "Mode": 2}, calls[0]
    assert calls[0][2] == {"Authorization": "Bearer sk-test"}, calls[0]
    print("[PASS] yuanbao_rows")


def test_yuanbao_params():
    """Cnt 只认 10~50 的五档（向上取档、封顶 50）；Mode/Site 没配就不传；Query 按 1500 字节截。"""
    seen = []

    def fake_post(url, payload, headers, timeout):
        seen.append(payload)
        return resp()

    with mock.patch.object(_search, "_post_json", fake_post):
        for k in (1, 5, 10, 11, 25, 60):
            web._search("王者荣耀 新英雄", k, {"api_key": "sk", "mode": 0, "site": "taptap.com"})
        assert [p["Cnt"] for p in seen] == [10, 10, 10, 20, 30, 50], seen
        assert all(p["Mode"] == 0 and p["Site"] == "taptap.com" for p in seen), seen

        web._search("q", 5, {"api_key": "sk"})
        assert seen[-1] == {"Query": "q", "Cnt": 10}, seen[-1]

        web._search("q", 5, {"api_key": "sk", "mode": "", "site": "  "})
        assert seen[-1] == {"Query": "q", "Cnt": 10}, seen[-1]

        long_q = "测" * 1000  # 3000 字节，超官方 1500 字节上限
        web._search(long_q, 5, {"api_key": "sk"})
        clipped = seen[-1]["Query"]
        assert len(clipped.encode("utf-8")) <= 1500, len(clipped.encode("utf-8"))
        assert len(clipped) == 500, len(clipped)  # 字节边界落在汉字中间，半个字符被丢掉

        try:
            web._search("q", 5, {"api_key": "sk", "mode": "abc"})
        except RuntimeError as e:
            assert "mode 只能是" in str(e), e
        else:
            raise AssertionError("mode 非 0/1/2 应拒绝")
        for url_cfg in ({"api_key": ""}, {"api_key": "   "}):
            try:
                web._search("q", 5, url_cfg)
            except RuntimeError as e:
                assert "api_key" in str(e), e
            else:
                raise AssertionError("没 key 不该发请求")
    print("[PASS] yuanbao_params")


def test_yuanbao_errors():
    """鉴权、参数不合法都是 HTTP 200 + Response.Error（不是 HTTP 状态码）：翻成人话，不能当成 0 条。"""
    assert "API KEY 无效" in web._api_error("UnauthorizedOperation")
    assert "未开通" in web._api_error("ResourceNotFound")
    assert "欠费" in web._api_error("ResourceUnavailable")
    assert "稍后再试" in web._api_error("RequestLimitExceeded")
    assert web._api_error("", "", 500) == "搜索服务返回 HTTP 500", web._api_error("", "", 500)
    assert web._error_body('{"Code":"InvalidParameter","Message":"x"}') == ("InvalidParameter", "x")
    assert web._error_body('{"Response":{"Error":{"Code":"AuthFailure","Message":"签名不对"}}}') == ("AuthFailure", "签名不对")
    assert web._error_body("不是 json") == ("", "")

    with mock.patch.object(_search, "_post_json",
                           lambda *a, **k: {"Response": {"Error": {"Code": "UnauthorizedOperation",
                                                                   "Message": "未授权操作。"}}}):
        try:
            web._search("q", 5, {"api_key": "sk"})
        except RuntimeError as e:
            assert "API KEY 无效" in str(e) and "未授权操作" in str(e), e
        else:
            raise AssertionError("HTTP 200 带 Error 应报错")
    with mock.patch.object(_search, "_post_json", lambda *a, **k: resp()):
        assert web._search("q", 5, {"api_key": "sk"}) == [], "没有 Error 的空 Pages 才是真 0 条"

    def http_error(status: int, body: dict):
        return urllib.error.HTTPError("https://api.wsa.cloud.tencent.com/SearchPro", status, "",
                                      {}, io.BytesIO(json.dumps(body).encode("utf-8")))

    def fake_urlopen(err):
        def _open(*a, **k):
            raise err
        return _open

    with mock.patch.object(_search.urllib.request, "urlopen",
                           fake_urlopen(http_error(403, {"Code": "UnauthorizedOperation", "Message": "x"}))):
        try:
            web._post_json("https://api.wsa.cloud.tencent.com/SearchPro", {"Query": "q"}, {}, 5.0)
        except RuntimeError as e:
            assert "API KEY 无效" in str(e) and "UnauthorizedOperation" in str(e), e
        else:
            raise AssertionError("403 应报错")
    with mock.patch.object(_search.urllib.request, "urlopen",
                           fake_urlopen(urllib.error.URLError("name not resolved"))):
        try:
            web._post_json("https://x.example", {}, {}, 5.0)
        except RuntimeError as e:
            assert "搜索服务连接失败" in str(e), e
        else:
            raise AssertionError("连不上应报错")
    with mock.patch.object(_search.urllib.request, "urlopen", lambda *a, **k: FakeResp(b"<html>not json", "text/html")):
        try:
            web._post_json("https://x.example", {}, {}, 5.0)
        except RuntimeError as e:
            assert "搜索返回格式异常" in str(e), e
        else:
            raise AssertionError("非 JSON 应报错")
    print("[PASS] yuanbao_errors")


def test_api_key_gate():
    """没填 api_key 就像没配 MiMo / Agnes 一样：工具不下发。"""
    assert not web.WebSearch(FakeRt({"enabled": True, "api_key": ""})).is_enabled()
    assert not web.WebSearch(FakeRt({"enabled": True, "api_key": "  "})).is_enabled()
    assert web.WebSearch(FakeRt({"enabled": True, "api_key": "sk-x"})).is_enabled()
    assert not web.WebSearch(FakeRt({"enabled": False, "api_key": "sk-x"})).is_enabled()

    def boom(*a, **k):
        raise AssertionError("未启用不该走到请求")

    tool = web.WebSearch(FakeRt({"enabled": True, "api_key": ""}))
    with mock.patch.object(_search, "_post_json", boom):
        out = asyncio.run(tool.run({"query": "q"}, {}))
    assert not out["ok"] and "api_key" in out["error"], out
    print("[PASS] api_key_gate")


def test_daily_quota():
    """计数落盘、跨天归零、0 = 不限、被拦的那次不占额度。"""
    d = Path(tempfile.mkdtemp(prefix="ggbot-quota-"))
    path = d / "usage.json"
    q = web._DailyQuota(path)
    assert q.take(0) == (True, 0), "0 = 不限"
    assert not path.exists(), "不限时不该写计数文件"
    assert [q.take(3)[0] for _ in range(3)] == [True, True, True]
    assert q.take(3) == (False, 3), "第 4 次该拦住，且额度没被它吃掉"
    assert json.loads(path.read_text(encoding="utf-8")) == {"day": web._today(), "count": 3}
    path.write_text(json.dumps({"day": "2026-01-01", "count": 99}), encoding="utf-8")
    assert q.take(3) == (True, 1), "跨天从 0 重新计"
    path.write_text("坏掉了", encoding="utf-8")
    assert q.take(3) == (True, 1), "读不出就当今天还没用过"
    # 落盘失败退化成"少计几次"：不该因为写不进文件把搜索锁死
    q2 = web._DailyQuota(d / "no-such-dir" / "usage.json")
    assert [q2.take(2)[0] for _ in range(4)] == [True] * 4
    print("[PASS] daily_quota")


def test_quota_gate_in_run():
    """到顶那次请求根本不发出去，且把「别再搜了」说给模型听；计数换了实例也认。"""
    cfg = {"enabled": True, "api_key": "sk-x", "max_search_per_day": 2}
    tool = web.WebSearch(FakeRt(cfg))
    n = 0

    def fake_post(*a, **k):
        nonlocal n
        n += 1
        return resp({"title": "王者荣耀 新英雄", "url": f"https://a.example/{n}", "passage": "新英雄"})

    with mock.patch.object(_search, "_post_json", fake_post):
        for _ in range(2):
            out = asyncio.run(tool.run({"query": "王者荣耀 新英雄"}, {}))
            assert out["ok"], out
        blocked = asyncio.run(tool.run({"query": "王者荣耀 新英雄"}, {}))
    assert n == 2, "拦住的那次不该走到请求"
    assert not blocked["ok"] and "2/2" in blocked["error"] and "别再搜" in blocked["error"], blocked

    # 计数在文件里：新实例（= 进程重启）接着认
    tool2 = web.WebSearch(FakeRt(cfg, data_dir=tool._quota.path.parent))
    with mock.patch.object(_search, "_post_json", fake_post):
        again = asyncio.run(tool2.run({"query": "王者荣耀 新英雄"}, {}))
    assert not again["ok"] and n == 2, (again, n)

    # 填 0 = 不限：一直放行，也不写计数文件
    tool3 = web.WebSearch(FakeRt({"enabled": True, "api_key": "sk-x", "max_search_per_day": 0}))
    with mock.patch.object(_search, "_post_json", fake_post):
        for _ in range(3):
            assert asyncio.run(tool3.run({"query": "王者荣耀 新英雄"}, {}))["ok"]
    assert not tool3._quota.path.exists()
    print("[PASS] quota_gate")


def test_relevance():
    terms = web._query_terms("瑟克斯遗纪 游戏 TapTap")
    assert {"瑟克", "克斯", "斯遗", "遗纪", "游戏", "taptap"} <= terms, terms
    junk = [{"title": "瑟（汉族拨弦乐器）_百度百科", "snippet": "瑟是中国古代拨弦乐器"},
            {"title": "瑟怎么读", "snippet": "拼音 sè"}]
    assert web._low_relevance("瑟克斯遗纪 游戏 TapTap", junk), junk
    good = [{"title": "新英雄列表页 - 王者荣耀爆料站 - 王者荣耀官方网站", "snippet": ""}]
    assert not web._low_relevance("王者荣耀 新英雄", good), good
    assert not web._low_relevance("……", junk), junk        # 拆不出词就不判
    assert not web._low_relevance("王者荣耀 新英雄", []), "没结果交给上层提示"

    # 不相干时直接回提示，不再花一轮抓正文
    body = resp(*[{"title": f"瑟（汉族拨弦乐器）_百度百科{i}", "url": f"https://a.example/{i}",
                   "passage": "古代拨弦乐器"} for i in (1, 2)])
    cfg = {"api_key": "sk", "read_max_chars": 1200, "timeout_sec": 15}

    def boom(*a, **k):
        raise AssertionError("不相干的结果不该再抓正文")

    with mock.patch.object(_search, "_post_json", lambda *a, **k: body), \
            mock.patch.object(_fetch, "_fetch", boom):
        out = asyncio.run(web.WebSearch(FakeRt(cfg)).run(
            {"query": "瑟克斯遗纪 游戏 TapTap", "read": "true"}, {}))
    assert len(out["results"]) == 2 and "不沾边" in out["note"], out

    # 相干时照原样返回，不带 note
    with mock.patch.object(_search, "_post_json", lambda *a, **k: body):
        ok = asyncio.run(web.WebSearch(FakeRt(cfg)).run({"query": "瑟 古代 拨弦 乐器"}, {}))
    assert "note" not in ok, ok
    print("[PASS] relevance")


def test_published_normalize():
    assert web._published("2026-10-29T08:00:00Z") == "2026-10-29"
    assert web._published("周四, 29 10月 2026 00:25:00 GMT") == "2026-10-29"
    assert web._published("Thu, 29 Oct 2026 00:25:00 GMT") == "2026-10-29"
    assert web._published("5 Jan 2026") == "2026-01-05"
    assert web._published("2026-09-29 00:00:00") == "2026-09-29"  # 元宝给的就是这个形状
    assert web._published("") == "" and web._published(None) == ""
    assert web._published("昨天") == ""
    print("[PASS] published_normalize")


def test_ssrf():
    bad = ["file:///etc/passwd", "http://127.0.0.1/", "http://localhost/",
           "http://10.0.0.1/", "http://169.254.169.254/", "http://user:pass@example.com/"]
    for url in bad:
        try:
            web._assert_public_url(url)
        except ValueError:
            continue
        raise AssertionError(f"应拒绝 {url}")
    fake = [(2, 1, 6, "", ("93.184.216.34", 443))]
    with mock.patch.object(_ssrf.socket, "getaddrinfo", return_value=fake):
        assert web._assert_public_url("https://example.com/x")
    print("[PASS] ssrf_guard")


def test_fetch():
    page = b"<html><head><title>T</title></head><body><p>" + b"x" * 2000 + b"</p></body></html>"
    # 抓取底层现在自己解析并锁定 IP，测试直接替掉 _http_get（状态码/类型/正文/最终 URL）
    def fake_get(url, timeout, max_bytes):
        return 200, "text/html; charset=utf-8", page, url

    with mock.patch.object(_fetch, "_http_get", fake_get):
        data = web._fetch("https://example.com/x", {"fetch_max_chars": 500})
    assert data["title"] == "T" and data["truncated"] is True
    assert len(data["content"]) <= 500, len(data["content"])
    with mock.patch.object(_fetch, "_http_get", lambda *a, **k: (200, "application/pdf", b"%PDF", "https://example.com/x")):
        try:
            web._fetch("https://example.com/x", {})
        except RuntimeError as e:
            assert "不支持" in str(e)
        else:
            raise AssertionError("非文本类型应拒绝")
    # 403 这类 WAF 拦截码仍按可渲染处理（交给浏览器兜底那条道）
    with mock.patch.object(_fetch, "_http_get", lambda *a, **k: (403, "text/html", b"<html>blocked</html>", "https://example.com/x")):
        try:
            web._fetch("https://example.com/x", {})
        except RuntimeError as e:
            assert "拒绝" in str(e) or "403" in str(e), e
        else:
            raise AssertionError("403 应报错而不是返回空正文")
    print("[PASS] fetch_extract_limits")


def test_search_read():
    body = resp(*[{"title": f"T{i}", "url": f"https://a.example/{i}", "passage": "S"}
                  for i in range(1, 5)])
    cfg = {"api_key": "sk", "read_max_chars": 1200, "timeout_sec": 15}
    seen = []

    def fake_fetch(url, _cfg, max_chars=None):
        seen.append((url, max_chars))
        if url.endswith("/2"):
            raise RuntimeError("抓取超时")
        return {"url": url, "title": "T", "content": "正文" + url[-1], "truncated": False}

    with mock.patch.object(_search, "_post_json", lambda *a, **k: body), \
            mock.patch.object(_fetch, "_fetch", fake_fetch):
        out = asyncio.run(web.WebSearch(FakeRt(cfg)).run({"query": "q", "k": 4, "read": "true"}, {}))
    rows = out["results"]
    assert len(rows) == 4, rows
    assert rows[0]["content"] == "正文1" and rows[2]["content"] == "正文3", rows
    assert rows[1]["content_error"] == "抓取超时", rows[1]   # 单页失败不拖累别的
    assert "content" not in rows[3] and "content_error" not in rows[3], rows[3]  # 只抓前 3 条
    # 并发抓取，谁先发出不看顺序，只看「只抓了前 3 条」这件事
    assert sorted(u for u, _ in seen) == ["https://a.example/1", "https://a.example/2",
                                          "https://a.example/3"], seen
    assert {c for _, c in seen} == {1200}, seen
    # read 关掉时不抓正文
    with mock.patch.object(_search, "_post_json", lambda *a, **k: body):
        out2 = asyncio.run(web.WebSearch(FakeRt(cfg)).run({"query": "q"}, {}))
    assert all("content" not in r for r in out2["results"]), out2
    print("[PASS] search_read")


def test_browser_fallback():
    cfg = {"fetch_max_chars": 6000, "timeout_sec": 15, "browser_timeout_sec": 25,
           "browser_render": True}

    def fake_fetch(url, _cfg, max_chars=None):
        if url.endswith("waf"):
            raise web._Blocked(405)
        if url.endswith("gone"):
            raise RuntimeError("网页返回 HTTP 404")
        return {"url": url, "title": "T", "content": "HTTP正文", "truncated": False}

    def rendered(urls, _cfg, chars):
        async def go():
            return [{"ok": True, "url": u, "title": "R", "content": f"浏览器正文{u[-3:]}"[:chars],
                     "truncated": False} for u in urls]
        return go()

    calls = []

    def spy_rendered(urls, _cfg, chars):
        calls.append(list(urls))
        return rendered(urls, _cfg, chars)

    tool = web.WebFetch(FakeRt(cfg))
    urls = ["https://a.example/waf", "https://b.example/ok", "https://c.example/gone"]
    with mock.patch.object(_fetch, "_fetch", fake_fetch), \
            mock.patch.object(_browser, "_render_pages", spy_rendered):
        many = asyncio.run(tool.run({"urls": urls}, {}))
        one = asyncio.run(tool.run({"url": "https://a.example/waf"}, {}))
    # 只有被 WAF 关在外面的那一条走浏览器；404 是真没了，不浪费一个浏览器
    assert all(c == ["https://a.example/waf"] for c in calls), calls
    assert many["pages"][0]["content"] == "浏览器正文waf", many
    assert many["pages"][0]["title"] == "R", many
    assert many["pages"][1]["content"] == "HTTP正文", many
    assert not many["pages"][2]["ok"] and "404" in many["pages"][2]["error"], many
    assert many["note"] == "2/3 页抓取成功", many
    assert one["ok"] and one["content"] == "浏览器正文waf" and "blocked_status" not in one, one

    # 一次最多兜底 BROWSER_MAX_PAGES 页，剩下的留着原来的拦截错误
    calls.clear()
    waf = [f"https://x{i}.example/waf" for i in range(web.BROWSER_MAX_PAGES + 1)]
    with mock.patch.object(_fetch, "_fetch", fake_fetch), \
            mock.patch.object(_browser, "_render_pages", spy_rendered):
        capped = asyncio.run(tool.run({"urls": waf}, {}))
    assert len(calls[0]) == web.BROWSER_MAX_PAGES, calls
    tail = capped["pages"][web.BROWSER_MAX_PAGES]
    assert not tail["ok"] and "405" in tail["error"], tail

    # 兜底自己也塌了：原始拦截码别丢，装法要说出来
    def broken(urls, _cfg, chars):
        async def go():
            raise RuntimeError("没装 playwright（装法：pip install playwright）")
        return go()

    with mock.patch.object(_fetch, "_fetch", fake_fetch), \
            mock.patch.object(_browser, "_render_pages", broken):
        dead = asyncio.run(tool.run({"url": "https://a.example/waf"}, {}))
    assert not dead["ok"] and "405" in dead["error"] and "playwright" in dead["error"], dead

    # browser_render=false：一个浏览器都别起
    touched = []

    async def never(urls, _cfg, chars):
        touched.append(urls)
        return []

    off = web.WebFetch(FakeRt({**cfg, "browser_render": False}))
    with mock.patch.object(_fetch, "_fetch", fake_fetch), \
            mock.patch.object(_browser, "_render_pages", never):
        skipped = asyncio.run(off.run({"url": "https://a.example/waf"}, {}))
    assert not touched, touched
    assert not skipped["ok"] and "405" in skipped["error"], skipped

    # 未显式配置 browser_render 时默认关闭：不能因为没写这个键就起 Chromium
    touched.clear()
    default_off = web.WebFetch(FakeRt({"fetch_max_chars": 6000, "timeout_sec": 15}))
    with mock.patch.object(_fetch, "_fetch", fake_fetch), \
            mock.patch.object(_browser, "_render_pages", never):
        default_skipped = asyncio.run(default_off.run({"url": "https://a.example/waf"}, {}))
    assert not touched, touched
    assert not default_skipped["ok"] and "405" in default_skipped["error"], default_skipped

    # search 的 read=true 同一条通道：进去不了就点明只剩旧快照
    body = resp(*[{"title": f"T{i}", "url": f"https://a{i}.example/waf", "passage": "S"}
                  for i in range(1, 3)])
    scfg = {"api_key": "sk", "read_max_chars": 1200, "timeout_sec": 15,
            "browser_render": True}
    with mock.patch.object(_search, "_post_json", lambda *a, **k: body), \
            mock.patch.object(_fetch, "_fetch", fake_fetch), \
            mock.patch.object(_browser, "_render_pages", spy_rendered):
        out = asyncio.run(web.WebSearch(FakeRt(scfg)).run({"query": "q", "read": True}, {}))
    assert all(r["content"].startswith("浏览器正文") for r in out["results"][:2]), out

    with mock.patch.object(_search, "_post_json", lambda *a, **k: body), \
            mock.patch.object(_fetch, "_fetch", fake_fetch), \
            mock.patch.object(_browser, "_render_pages", broken):
        stale = asyncio.run(web.WebSearch(FakeRt(scfg)).run({"query": "q", "read": True}, {}))
    assert "旧快照" in stale["results"][0]["content_error"], stale
    print("[PASS] browser_fallback")


class FakeRoute:
    def __init__(self, url, rtype="document"):
        self.request = types.SimpleNamespace(url=url, resource_type=rtype)
        self.action = ""

    async def abort(self):
        self.action = "abort"

    async def continue_(self):
        self.action = "continue"


def test_guard_route():
    internal = ["http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/",
                "http://100.100.100.200/latest/meta-data/", "http://10.0.0.8/",
                "file:///etc/passwd"]
    routes = [FakeRoute(u) for u in internal]
    routes.append(FakeRoute("https://cdn.example.com/a.png", rtype="image"))

    async def go():
        for r in routes:
            await web._guard_route(r)
        return [r.action for r in routes]

    acts = asyncio.run(go())
    assert all(a == "abort" for a in acts[:5]), acts      # 内网/元数据/非 http 一律掐掉
    assert acts[5] == "abort", acts                       # 图片字体不需要，顺带少一半请求

    # 校验过了的文档请求才放行（这里挡掉 DNS，只验放行/拦截这条判断）
    ok = FakeRoute("https://example.com/x")
    with mock.patch.object(_ssrf, "_assert_public_url", lambda u: u):
        asyncio.run(web._guard_route(ok))
    assert ok.action == "continue", ok.action
    print("[PASS] guard_route_ssrf")


def test_fetch_batch():
    cfg = {"fetch_max_chars": 6000, "timeout_sec": 15}

    def fake_fetch(url, _cfg, max_chars=None):
        if url.endswith("bad"):
            raise RuntimeError("网页返回 HTTP 404")
        return {"url": url, "title": "T", "content": "C", "truncated": False}

    tool = web.WebFetch(FakeRt(cfg))
    with mock.patch.object(_fetch, "_fetch", fake_fetch):
        one = asyncio.run(tool.run({"url": "https://a.example/ok"}, {}))
        many = asyncio.run(tool.run({"urls": ["https://a.example/ok", "https://b.example/ok",
                                             "https://c.example/bad", "  "]}, {}))
        none = asyncio.run(tool.run({}, {}))
    assert one["ok"] and one["content"] == "C" and one["url"] == "https://a.example/ok", one
    assert len(many["pages"]) == 3, many
    assert many["pages"][0]["ok"] and not many["pages"][2]["ok"], many
    assert many["pages"][2]["error"] == "网页返回 HTTP 404", many
    assert many["note"] == "2/3 页抓取成功", many
    assert not none["ok"], none
    print("[PASS] fetch_batch")


def test_thin_shell():
    """200 但正文是 JS 空壳的 HTML 也该起浏览器；短正文的 JSON 不该白起一个 Chromium。"""
    cfg = {"fetch_max_chars": 6000, "timeout_sec": 15, "browser_render": True}

    def shell_fetch(url, _cfg, max_chars=None):
        if url.endswith("spa"):
            return {"url": url, "title": "", "content": "Please wait...",
                    "truncated": False, "html": True}
        if url.endswith("json"):
            return {"url": url, "title": "", "content": '{"ok":true}',
                    "truncated": False, "html": False}
        return {"url": url, "title": "T", "content": "够长的正文" * 40,
                "truncated": False, "html": True}

    def fat_render(urls, _cfg, chars):
        calls.append(list(urls))

        async def go():
            return [{"ok": True, "url": u, "title": "R", "content": "真正文" * 50,
                     "truncated": False} for u in urls]
        return go()

    calls = []
    tool = web.WebFetch(FakeRt(cfg))
    urls = ["https://a.example/spa", "https://b.example/json", "https://c.example/long"]
    with mock.patch.object(_fetch, "_fetch", shell_fetch), \
            mock.patch.object(_browser, "_render_pages", fat_render):
        many = asyncio.run(tool.run({"urls": urls}, {}))
    assert calls == [["https://a.example/spa"]], calls        # 空壳那一条才值得再渲
    assert many["pages"][0]["content"].startswith("真正文"), many
    assert many["pages"][1]["content"] == '{"ok":true}', many  # JSON 短正文照原样交出去
    assert many["pages"][2]["content"].startswith("够长的正文"), many
    assert all("html" not in p for p in many["pages"]), many   # 内部字段不交给模型
    assert many["note"] == "3/3 页抓取成功", many

    def broken_render(urls, _cfg, chars):
        async def go():
            raise RuntimeError("没装 playwright（装法：pip install playwright）")
        return go()

    with mock.patch.object(_fetch, "_fetch", shell_fetch), \
            mock.patch.object(_browser, "_render_pages", broken_render):
        dead = asyncio.run(tool.run({"url": "https://a.example/spa"}, {}))
    # 兜底起不来不能把已经拿到的一页正文换成错误：它本来就是抓到了的，只是薄
    assert dead["ok"] and dead["content"] == "Please wait...", dead
    print("[PASS] thin_shell")


def test_render_blocked():
    """浏览器进去看到的仍是拦截页时算失败并留住状态码，别把 WAF 的公告当正文交出去。"""
    class Resp:
        status = 405

    class Page:
        url = "https://waf.example/"

        async def goto(self, url, **_kw):
            return Resp()

        async def close(self):
            pass

    class Ctx:
        async def route(self, _pattern, _handler):
            pass

        async def new_page(self):
            return Page()

    class Browser:
        async def new_context(self, **_kw):
            return Ctx()

        async def close(self):
            pass

    class Chromium:
        async def launch(self, **_kw):
            return Browser()

    class Playwright:
        chromium = Chromium()

    class CML:
        async def __aenter__(self):
            return Playwright()

        async def __aexit__(self, *_a):
            return False

    mod = types.ModuleType("playwright")
    api = types.ModuleType("playwright.async_api")
    api.async_playwright = lambda: CML()
    api.TimeoutError = TimeoutError
    mod.async_api = api
    with mock.patch.dict(sys.modules, {"playwright": mod, "playwright.async_api": api}):
        out = asyncio.run(web._render_pages(["https://waf.example/"], {"browser_timeout_sec": 10}, 1000))
    assert len(out) == 1 and not out[0]["ok"], out
    assert out[0]["blocked_status"] == 405, out
    assert "拦截页" in out[0]["error"] and "405" in out[0]["error"], out
    print("[PASS] render_blocked")


if __name__ == "__main__":
    test_extract()
    test_decode()
    test_yuanbao_rows()
    test_yuanbao_params()
    test_yuanbao_errors()
    test_api_key_gate()
    test_daily_quota()
    test_quota_gate_in_run()
    test_relevance()
    test_published_normalize()
    test_ssrf()
    test_fetch()
    test_search_read()
    test_fetch_batch()
    test_guard_route()
    test_browser_fallback()
    test_thin_shell()
    test_render_blocked()
    print("ALL PASS")
