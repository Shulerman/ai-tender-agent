from __future__ import annotations

from typing import Any

DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_SESSION_CACHE_BY_SCOPE: dict[str, dict[str, Any]] = {}


def get_cached_session(scope: str = "default") -> tuple[dict[str, str], str]:
    entry = _SESSION_CACHE_BY_SCOPE.get(scope)
    if not entry:
        return {}, DEFAULT_BROWSER_UA
    cookies = dict(entry.get("cookies") or {})
    ua = str(entry.get("user_agent") or DEFAULT_BROWSER_UA)
    return cookies, ua


def store_cached_session(cookies: dict[str, str], user_agent: str, scope: str = "default") -> None:
    if cookies:
        _SESSION_CACHE_BY_SCOPE[scope] = {
            "cookies": dict(cookies),
            "user_agent": user_agent or DEFAULT_BROWSER_UA,
        }


def clear_session_cache(scope: str | None = None) -> None:
    if scope is None:
        _SESSION_CACHE_BY_SCOPE.clear()
    else:
        _SESSION_CACHE_BY_SCOPE.pop(scope, None)


def looks_like_bot_challenge(html_text: str, extra_markers: tuple[str, ...] = ()) -> bool:
    if not html_text:
        return False
    lowered = html_text.casefold()
    markers = (
        "anubis_challenge",
        "проверяем, что вы не робот",
        "ddos-guard",
        "cf-browser-verification",
        "just a moment...",
    ) + tuple(m.casefold() for m in extra_markers)
    return any(marker in lowered for marker in markers)


def fetch_session_via_playwright(
    target_url: str,
    *,
    timeout_ms: int = 45000,
    wait_until: str = "domcontentloaded",
    wait_for_expression: str | None = None,
    settle_ms: int = 1500,
    ignore_https_errors: bool = True,
    user_agent: str = DEFAULT_BROWSER_UA,
) -> tuple[dict[str, str], str]:
    """Open target_url in headless Chromium via Playwright and return (cookies, user_agent)."""
    from playwright.sync_api import sync_playwright

    ua = user_agent or DEFAULT_BROWSER_UA
    cookies_dict: dict[str, str] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(user_agent=ua, ignore_https_errors=ignore_https_errors)
            page = context.new_page()
            page.goto(target_url, wait_until=wait_until, timeout=timeout_ms)
            if wait_for_expression:
                try:
                    page.wait_for_function(wait_for_expression, timeout=min(timeout_ms, 30000))
                except Exception:
                    pass
            if settle_ms > 0:
                page.wait_for_timeout(settle_ms)
            for cookie in context.cookies():
                name = cookie.get("name")
                value = cookie.get("value")
                if name and value is not None:
                    cookies_dict[str(name)] = str(value)
        finally:
            browser.close()

    return cookies_dict, ua
