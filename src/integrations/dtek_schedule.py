"""ДТЕК Одеські електромережі — расписание отключений света.

Архитектура:
- Юзер (ты) периодически кидает Альтрону скрин графика с сайта ДТЭК.
- parse_schedule_screenshot(img, settings, gemini) распознаёт таблицу через
  Gemini Vision → возвращает dict {hour: status} для указанной даты/линии.
- store_schedule(memory, date, line, schedule) сохраняет в OutageSchedule.
- Lookup helpers (get_today_schedule, get_current_slot_status,
  get_next_off_window, get_next_on_time) используются Altron tools и
  GridWatcher для «по графику или аварийное».

Статусы часа:
- "on"              — свет весь час
- "off"             — нет весь час
- "off_second_half" — отключат на 30 мин
- "on_second_half"  — включат на 30 мин
"""
from __future__ import annotations

import json
import re
from datetime import datetime, date as date_cls, timedelta
from typing import Any

import structlog
from sqlalchemy import delete as sql_delete
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

log = structlog.get_logger()


VALID_STATUSES = ("on", "off", "off_second_half", "on_second_half")


async def parse_schedule_screenshot(
    image_path: str,
    gemini_client: Any,
    default_line: int = 2,
) -> dict[str, Any] | None:
    """Распознаём скрин ДТЭК. image_path — путь к сохранённому файлу.
    Возвращаем dict:
      {"date": "YYYY-MM-DD", "line": 1|2, "schedule": {0..23: status}}
    или None если распознать не удалось."""
    if not gemini_client:
        log.warning("dtek_parse_no_gemini")
        return None

    prompt = (
        "На изображении — скриншот графика отключений света с сайта ДТЕК "
        "«Одеські електромережі». Нужно извлечь данные.\n\n"
        "Структура: внизу таблица 24 часа (00-01, 01-02, …, 23-24). "
        "В ячейках могут быть: пустая (свет есть), иконка молнии (свет нет), "
        "иконка молнии со стрелкой в левой половине (отключат во второй "
        "половине часа) или в правой (включат во второй половине).\n\n"
        "Также на скрине есть:\n"
        "• Дата (обычно «на сьогодні DD.MM.YY» или «на завтра DD.MM.YY»)\n"
        "• Активная линия (Лінія 1 или Лінія 2) — она выделена / подчёркнута / "
        "обведена жёлтым, в отличие от неактивной.\n\n"
        "Ответь СТРОГО в JSON, без Markdown-обрамления:\n"
        '{"date": "YYYY-MM-DD", "line": 1 ИЛИ 2, "schedule": '
        '{"0": "on", "1": "on", ..., "23": "off"}}\n\n'
        "Используй статусы: on / off / off_second_half / on_second_half.\n"
        f"Если линию не видно явно — ставь line={default_line}.\n"
        "Если дата видна как DD.MM.YY (2-значный год), 25→2025, 26→2026, 27→2027."
    )
    try:
        reply = await gemini_client.vision_complete(
            image_path=image_path,
            prompt=prompt,
            max_tokens=1500,
        )
    except Exception:
        log.exception("dtek_parse_vision_failed")
        return None
    if not reply:
        return None

    # Выковыриваем JSON из ответа — модель иногда оборачивает в ```json ...```.
    text = reply.strip()
    m = re.search(r"\{[\s\S]+\}", text)
    if not m:
        log.warning("dtek_parse_no_json", reply=text[:200])
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        log.warning("dtek_parse_bad_json", snippet=text[:200])
        return None

    # Валидация
    date_str = data.get("date", "")
    line = data.get("line", default_line)
    raw_schedule = data.get("schedule") or {}
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except Exception:
        log.warning("dtek_parse_bad_date", date=date_str)
        return None
    try:
        line = int(line)
        if line not in (1, 2):
            line = default_line
    except Exception:
        line = default_line

    schedule: dict[int, str] = {}
    for key, value in raw_schedule.items():
        try:
            hour = int(key)
        except Exception:
            continue
        if not (0 <= hour <= 23):
            continue
        status = str(value).strip().lower()
        if status not in VALID_STATUSES:
            # Терпим типовые варианты от модели
            status_map = {
                "none": "on", "false": "on", "true": "off",
                "partial_off": "off_second_half",
                "partial_on": "on_second_half",
            }
            status = status_map.get(status, "on")
        schedule[hour] = status

    if len(schedule) < 20:
        # Явно недобор — модель скорее всего ошиблась
        log.warning("dtek_parse_incomplete", hours=len(schedule))
        return None
    # Добить недостающие часы как "on"
    for h in range(24):
        schedule.setdefault(h, "on")

    return {"date": date_str, "line": line, "schedule": schedule}


async def store_schedule(
    memory: Any, date_str: str, line: int, schedule: dict[int, str],
    source: str = "vision",
) -> int:
    """Сохранить распарсенный график в OutageSchedule. Заменяем существующие
    строки для этой (date, line). Возвращаем кол-во вставленных."""
    from src.db.models import OutageSchedule
    from src.utils.time import iso_now
    now = iso_now()
    async with AsyncSession(memory._engine, expire_on_commit=False) as conn:
        # Удалить старые записи на эту дату+линию
        await conn.execute(
            sql_delete(OutageSchedule).where(
                OutageSchedule.date == date_str,
                OutageSchedule.line == line,
            )
        )
        # Вставить новые
        rows = [
            {"date": date_str, "line": line, "hour": h,
             "status": schedule.get(h, "on"), "source": source,
             "updated_at": now}
            for h in range(24)
        ]
        if rows:
            await conn.execute(insert(OutageSchedule), rows)
        await conn.commit()
    log.info("dtek_schedule_stored", date=date_str, line=line, hours=len(rows), source=source)
    return len(rows)


async def get_schedule_for_date(
    memory: Any, date_str: str, line: int,
) -> dict[int, str] | None:
    """Вернуть {hour: status} или None если на дату нет данных."""
    from src.db.models import OutageSchedule
    async with AsyncSession(memory._engine, expire_on_commit=False) as conn:
        result = await conn.execute(
            select(OutageSchedule)
            .where(OutageSchedule.date == date_str, OutageSchedule.line == line)
            .order_by(OutageSchedule.hour)
        )
        rows = result.scalars().all()
    if not rows:
        return None
    return {r.hour: r.status for r in rows}


# ─── Analyze helpers ────────────────────────────────────────────────

def _is_off_at_minute(status: str, minute: int) -> bool:
    """Есть ли свет в указанную минуту часа с таким статусом."""
    if status == "on":
        return False
    if status == "off":
        return True
    if status == "off_second_half":
        return minute >= 30
    if status == "on_second_half":
        return minute < 30
    return False


async def get_current_slot_status(
    memory: Any, now_kyiv_dt: datetime, line: int,
) -> dict[str, Any]:
    """Что по графику СЕЙЧАС. Возвращает:
      {"planned_off": bool, "hour": int, "status": str,
       "date": str, "has_schedule": bool}"""
    date_str = now_kyiv_dt.date().isoformat()
    schedule = await get_schedule_for_date(memory, date_str, line)
    if not schedule:
        return {
            "planned_off": False, "has_schedule": False,
            "hour": now_kyiv_dt.hour, "status": "unknown",
            "date": date_str,
        }
    status = schedule.get(now_kyiv_dt.hour, "on")
    off = _is_off_at_minute(status, now_kyiv_dt.minute)
    return {
        "planned_off": off, "has_schedule": True,
        "hour": now_kyiv_dt.hour, "status": status,
        "date": date_str,
    }


async def get_next_on_time(
    memory: Any, now_kyiv_dt: datetime, line: int,
) -> str | None:
    """Если сейчас по графику свет выключен — вернуть HH:MM когда включат.
    None если свет сейчас есть или графика нет."""
    cur = await get_current_slot_status(memory, now_kyiv_dt, line)
    if not cur["planned_off"]:
        return None
    # Ищем первый час вперёд где свет вернётся. Горизонт — 36 часов.
    cursor = now_kyiv_dt.replace(minute=0, second=0, microsecond=0)
    for step in range(36):
        slot = cursor + timedelta(hours=step)
        date_str = slot.date().isoformat()
        schedule = await get_schedule_for_date(memory, date_str, line)
        if not schedule:
            return None
        status = schedule.get(slot.hour, "on")
        if status == "on":
            return slot.strftime("%H:%M")
        if status == "on_second_half":
            return slot.replace(minute=30).strftime("%H:%M")
    return None


async def get_next_off_window(
    memory: Any, now_kyiv_dt: datetime, line: int,
) -> dict[str, str] | None:
    """Следующее отключение по графику. Возвращает {start:"HH:MM", end:"HH:MM"}
    или None если в ближайшие сутки отключений не ожидается."""
    cur = await get_current_slot_status(memory, now_kyiv_dt, line)
    if cur["planned_off"]:
        # Сейчас уже без света — «следующее» нам неинтересно, вернём что есть.
        return None
    cursor = now_kyiv_dt.replace(minute=0, second=0, microsecond=0)
    start: datetime | None = None
    for step in range(48):
        slot = cursor + timedelta(hours=step)
        date_str = slot.date().isoformat()
        schedule = await get_schedule_for_date(memory, date_str, line)
        if not schedule:
            if start:
                break
            return None
        status = schedule.get(slot.hour, "on")
        if start is None:
            if status in ("off", "off_second_half"):
                start = slot
                if status == "off_second_half":
                    start = slot.replace(minute=30)
            continue
        # Ищем конец окна
        if status == "on":
            end = slot
            return {"start": start.strftime("%H:%M"),
                    "end": end.strftime("%H:%M"),
                    "date": start.date().isoformat()}
        if status == "on_second_half":
            end = slot.replace(minute=30)
            return {"start": start.strftime("%H:%M"),
                    "end": end.strftime("%H:%M"),
                    "date": start.date().isoformat()}
    return None


async def get_today_summary(
    memory: Any, now_kyiv_dt: datetime, line: int,
) -> dict[str, Any]:
    """Удобный summary для Альтрона: все окна отключений на сегодня
    в формате [{start:HH:MM, end:HH:MM}, ...]."""
    date_str = now_kyiv_dt.date().isoformat()
    schedule = await get_schedule_for_date(memory, date_str, line)
    if not schedule:
        return {"date": date_str, "line": line, "has_schedule": False,
                "windows": []}
    windows: list[dict[str, str]] = []
    cur_start: datetime | None = None
    base = now_kyiv_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    for h in range(24):
        status = schedule.get(h, "on")
        slot = base + timedelta(hours=h)
        if cur_start is None:
            if status == "off":
                cur_start = slot
            elif status == "off_second_half":
                cur_start = slot.replace(minute=30)
        else:
            if status == "on":
                windows.append({"start": cur_start.strftime("%H:%M"),
                                "end": slot.strftime("%H:%M")})
                cur_start = None
            elif status == "on_second_half":
                windows.append({"start": cur_start.strftime("%H:%M"),
                                "end": slot.replace(minute=30).strftime("%H:%M")})
                cur_start = None
    if cur_start is not None:
        windows.append({"start": cur_start.strftime("%H:%M"), "end": "24:00"})
    return {"date": date_str, "line": line, "has_schedule": True,
            "windows": windows}


# ─── ETA helper ─────────────────────────────────────────────────────

def format_eta_until(target_hm: str, now_kyiv_dt: datetime) -> str:
    """'14:30' → 'через 1 ч 24 мин' или 'через 42 мин'.
    Если target в прошлом сегодня — переносим на завтра."""
    try:
        hh, mm = target_hm.split(":")
        target = now_kyiv_dt.replace(hour=int(hh), minute=int(mm),
                                     second=0, microsecond=0)
    except Exception:
        return ""
    if target <= now_kyiv_dt:
        target = target + timedelta(days=1)
    delta_min = int((target - now_kyiv_dt).total_seconds() / 60)
    if delta_min < 60:
        return f"через {delta_min} мин"
    h, m = divmod(delta_min, 60)
    if m == 0:
        return f"через {h} ч"
    return f"через {h} ч {m} мин"


# ─── Reason from news ─────────────────────────────────────────────

_REASON_KEYWORDS = (
    "дтек", "дтэк", "електромереж", "електроенерг", "електропостач",
    "світло", "свет", "світла", "струм", "знеструм",
    "аварій", "обстріл", "обстрел", "пошкодж", "ракетн", "дрон",
    "відключ", "отключ", "відновл", "восстанов", "ремонт",
)
_HOT_KEYWORDS = ("аварій", "обстріл", "обстрел", "пошкодж", "ракет",
                 "дрон", "удар", "атак", "знеструм", "ремонт")


async def find_outage_reason_from_news(
    memory: Any, now_kyiv_dt: datetime, lookback_minutes: int = 90,
) -> str | None:
    """Поискать причину свежего отключения в постах Дозорного за
    последние lookback_minutes. Возвращаем короткую выжимку или None."""
    from src.db.models import NewsPost
    from sqlalchemy import select
    cutoff = (now_kyiv_dt - timedelta(minutes=lookback_minutes)).isoformat()
    try:
        async with memory._engine.connect() as conn:
            rows = list(await conn.execute(
                select(NewsPost)
                .where(NewsPost.date >= cutoff)
                .order_by(NewsPost.date.desc())
                .limit(200)
            ))
    except Exception:
        log.exception("dtek_reason_news_fetch_failed")
        return None

    for r in rows:
        text = (getattr(r, "text", "") or "").lower()
        if not any(k in text for k in _REASON_KEYWORDS):
            continue
        if any(hot in text for hot in _HOT_KEYWORDS):
            # Срезаем первые 2 предложения из оригинального текста
            raw = (getattr(r, "text", "") or "").strip()
            snippet = raw.split("\n\n", 1)[0]
            snippet = snippet[:280].rstrip()
            if len(raw) > len(snippet):
                snippet += "…"
            return snippet
    return None


# ─── Power budget ─────────────────────────────────────────────────

def calc_power_budget(
    battery_pct: float | int | None,
    minutes_until_grid: int | None,
    battery_capacity_wh: int = 5000,
    safe_pct_floor: int = 20,
) -> dict[str, Any]:
    """Сколько Вт можно потреблять чтобы батарея дожила до grid-back.

    battery_capacity_wh — ёмкость банка в Вт·ч (по умолчанию 5000 = 5 кВт·ч
    типовая конфигурация LuxPower + аккумулятор).
    safe_pct_floor — не сажать ниже этого SOC%.

    Возвращаем {"max_watts": int, "usable_wh": int} или {} если данных нет.
    """
    if battery_pct is None or minutes_until_grid is None or minutes_until_grid <= 0:
        return {}
    try:
        usable_pct = max(0.0, float(battery_pct) - float(safe_pct_floor))
    except Exception:
        return {}
    usable_wh = int(battery_capacity_wh * usable_pct / 100.0)
    hours = minutes_until_grid / 60.0
    if hours <= 0:
        return {}
    max_watts = int(usable_wh / hours)
    return {"max_watts": max_watts, "usable_wh": usable_wh,
            "until_min": minutes_until_grid,
            "battery_pct": int(battery_pct)}
