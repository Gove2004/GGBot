"""面板的安全层与把手（对外门面）。

实现已拆为两块：security.py 放纯安全原语（响应头/脱敏/同源/Cookie 签名/资源读数），
panel.py 放 Panel 把手、门禁依赖 protected_router 与登录三条公开路由。
调用方继续 `from ggbot.web.guards import ...`，导入面不变。
"""

from __future__ import annotations

from ggbot.web.panel import (  # noqa: F401
    LoginIn, Panel, auth_state, authenticated, login, logout, open_router,
    panel_of, protected_router,
)
from ggbot.web.security import (  # noqa: F401
    API_RATE_LIMIT, API_RATE_WINDOW_SEC, COOKIE_NAME, CSP, LOGIN_MAX_FAILS,
    LOGIN_WINDOW_SEC, RATE_MAP_MAX, SECURITY_HEADERS, SESSION_MAX_AGE,
    _rel, _rss_bytes, _same_origin, _session_value, mask_secrets, rel_path,
    rss_bytes, same_origin, session_value,
)