"""Авто-скрапер графика ДТЭК с сайта dtek-oem.com.ua.

Запускается раз в сутки утром (07:00 Киев).

Стратегия:
1. GET страницы `/ua/shutdowns` с параметрами адреса.
2. Если ответ > 50KB и содержит маркер графика в HTML — пытаемся парсить
   прямо из HTML (ищем data-* атрибуты, inline JSON, таблицу часов).
3. Если HTML — пустой React-shell без данных (всё на JS) — fallback:
   берём vision-парсер. Не можем сделать скриншот без headless-браузера,
   поэтому логируем и ждём ручного скрина (юзер уже подписан на эту схему).
4. При любом успехе — store_schedule() как обычно.

Этот модуль НЕ требует Selenium/Playwright. Если сайт отдаёт только
React-shell — мы просто логируем 'dtek_scraper_js_rendered_fallback_needed'
и ничего не делаем. Юзер получит в утренней сводке подсказку кинуть скрин.
"""
from __future__ import annotations

import json
import re
from typing import Any

import aiohttp
import structlog

log = structlog.get_logger()

DTEK_URL = "https://www.dtek-oem.com.ua/ua/shutdowns"
UA_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9",
    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8",
}


async def fetch_dtek_html() -> str | None:
    """Скачиваем страницу ДТЭК. Возвращаем HTML или None при провале."""
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout, headers=UA_HEADERS) as session:
            async with session.get(DTEK_URL) as resp:
                if resp.status >= 400:
                    log.warning("dtek_scraper_http_error", status=resp.status)
                    return None
                text = await resp.text()
                return text
    except Exception as e:
        log.warning("dtek_scraper_fetch_failed", err=str(e)[:200])
        return None


def _looks_like_react_shell(html: str) -> bool:
    """Эвристика: если HTML < 50KB и содержит только <div id="__next"></div>
    без данных — это пустой React-shell, данные подтягиваются JS-ом."""
    if len(html) < 50_000:
        return True
    if '<div id="__next"></div>' in html or "window.__NEXT_DATA__" not in html:
        # На Next.js данные обычно в __NEXT_DATA__
        return "__NEXT_DATA__" not in html
    return False


def extract_next_data_json(html: str) -> dict | None:
    """Выковыриваем __NEXT_DATA__ JSON (Next.js hydration) если он есть.
    Там обычно лежит полный initial state со всем графиком."""
    m = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.+?)</script>',
        html, re.DOTALL,
    )
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        log.exception("dtek_scraper_next_data_parse_failed")
        return None


async def try_refresh_schedule(
    memory: Any, settings: Any, gemini_client: Any = None,
) -> dict[str, Any]:
    """Главная точка входа — вызывается планировщиком.
    Возвращает отчёт:
      {"ok": bool, "reason": str, "html_len": int, "stored": bool}
    """
    html = await fetch_dtek_html()
    if not html:
        return {"ok": False, "reason": "network_or_dns_fail",
                "html_len": 0, "stored": False}

    # Пробуем вытащить __NEXT_DATA__ (Next.js SSR)
    next_data = extract_next_data_json(html)
    if next_data:
        log.info("dtek_scraper_got_next_data", keys=list((next_data.get("props") or {}).keys()))
        # TODO: когда увидим реальную структуру от Railway — допишем парсер.
        # Пока просто логируем размер и ждём ручного скрина.
        return {
            "ok": True, "reason": "next_data_found_pending_parse",
            "html_len": len(html), "stored": False,
            "next_data_sample": str(next_data)[:500],
        }

    # React-shell (данные только через JS)
    if _looks_like_react_shell(html):
        log.warning("dtek_scraper_js_rendered", html_len=len(html))
        return {"ok": False, "reason": "js_rendered_no_data",
                "html_len": len(html), "stored": False}

    # Может быть страница отдаёт HTML с таблицей графика напрямую — ищем маркер
    if "Графік відключень" in html or "график отключений" in html.lower():
        log.info("dtek_scraper_got_html", html_len=len(html))
        # TODO: когда разберём точный формат — парсим таблицу регексами.
        return {"ok": True, "reason": "html_with_schedule_pending_parse",
                "html_len": len(html), "stored": False}

    log.info("dtek_scraper_unrecognized_format", html_len=len(html))
    return {"ok": False, "reason": "unrecognized_format",
            "html_len": len(html), "stored": False}


def register_dtek_scraper_job(scheduler, memory: Any, settings: Any, gemini_client: Any = None) -> None:
    """Прописать cron в APScheduler: пытаться раз в сутки в 07:15 Kyiv."""
    from src.utils.time import KYIV_TZ
    scheduler.add_job(
        try_refresh_schedule,
        trigger="cron", hour=7, minute=15,
        timezone=KYIV_TZ,
        id="dtek_scraper_daily", replace_existing=True,
        kwargs={"memory": memory, "settings": settings, "gemini_client": gemini_client},
    )
    log.info("dtek_scraper_registered")
