"""SQLAlchemy 2.0 async ORM models for Family HQ.

Tables: users, messages, pending_queue, approval_requests, news_channels,
        news_posts, active_alerts, user_rules, agent_settings, event_log,
        external_health, family_members, health_records, introduced_foods,
        agents, agent_hiring_requests, agent_archive
"""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# users
# ---------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"

    tg_user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(
        String, nullable=False, default="pending"
    )  # 'owner'|'pending'|'guest'|'denied'
    can_approve: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


# ---------------------------------------------------------------------------
# messages
# ---------------------------------------------------------------------------


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("chat_id", "tg_message_id", name="uq_messages_chat_msg"),
        Index("idx_messages_date", "date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    chat_id: Mapped[int] = mapped_column(Integer, nullable=False)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String, nullable=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    has_media: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    media_path: Mapped[str | None] = mapped_column(String, nullable=True)
    date: Mapped[str] = mapped_column(String, nullable=False)
    parsed_actions: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# pending_queue
# ---------------------------------------------------------------------------


class PendingQueue(Base):
    __tablename__ = "pending_queue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("messages.id"), nullable=True
    )
    intended_agents: Mapped[str] = mapped_column(Text, nullable=False)
    enqueued_at: Mapped[str] = mapped_column(String, nullable=False)
    processed_at: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# approval_requests
# ---------------------------------------------------------------------------


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    requester_id: Mapped[int] = mapped_column(Integer, nullable=False)
    approver_id: Mapped[int] = mapped_column(Integer, nullable=False)
    action_type: Mapped[str] = mapped_column(String, nullable=False)
    action_data: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="pending"
    )  # 'pending'|'approved'|'denied'|'expired'
    requested_at: Mapped[str] = mapped_column(String, nullable=False)
    resolved_at: Mapped[str | None] = mapped_column(String, nullable=True)
    expires_at: Mapped[str] = mapped_column(String, nullable=False)


# ---------------------------------------------------------------------------
# news_channels
# ---------------------------------------------------------------------------


class NewsChannel(Base):
    __tablename__ = "news_channels"

    channel_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    category: Mapped[str] = mapped_column(
        String, nullable=False
    )  # 'critical'|'important'|'background'
    region: Mapped[str | None] = mapped_column(String, nullable=True)
    mode: Mapped[str] = mapped_column(
        String, nullable=False, default="silent"
    )  # 'alert'|'silent'|'digest'
    added_at: Mapped[str] = mapped_column(String, nullable=False)
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


# ---------------------------------------------------------------------------
# news_posts
# ---------------------------------------------------------------------------


class NewsPost(Base):
    __tablename__ = "news_posts"
    __table_args__ = (
        UniqueConstraint("channel_id", "tg_message_id", name="uq_news_posts_chan_msg"),
        Index("idx_news_date", "date"),
        Index("idx_news_alerts", "is_alert", "date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    channel_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("news_channels.channel_id"), nullable=True
    )
    tg_message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    date: Mapped[str] = mapped_column(String, nullable=False)
    is_alert: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    alert_region: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# active_alerts
# ---------------------------------------------------------------------------


class ActiveAlert(Base):
    __tablename__ = "active_alerts"

    region: Mapped[str] = mapped_column(String, primary_key=True)
    started_at: Mapped[str] = mapped_column(String, nullable=False)
    sources: Mapped[str] = mapped_column(Text, nullable=False)
    announced_at: Mapped[str] = mapped_column(String, nullable=False)
    last_update_at: Mapped[str] = mapped_column(String, nullable=False)
    # ID сообщения-карточки в Telegram (для editMessageText вместо спама)
    tg_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Кешированный JSON digest — что летит/куда/когда (LLM analysis)
    digest_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class AlertPost(Base):
    """Буфер сырых постов из каналов во время активной тревоги.
    Используется для LLM-анализа и построения digest'a."""
    __tablename__ = "alert_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    region: Mapped[str] = mapped_column(String, nullable=False, index=True)
    channel_id: Mapped[int] = mapped_column(Integer, nullable=False)
    channel_title: Mapped[str | None] = mapped_column(String, nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[str] = mapped_column(String, nullable=False, index=True)


# ---------------------------------------------------------------------------
# shopping_list — geo-aware shopping reminders
# ---------------------------------------------------------------------------


class ShoppingItem(Base):
    __tablename__ = "shopping_list"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item: Mapped[str] = mapped_column(String, nullable=False)
    quantity: Mapped[str | None] = mapped_column(String, nullable=True)
    place: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # 'АТБ' | 'Сільпо' | 'аптека' | None=anywhere
    added_by: Mapped[str | None] = mapped_column(String, nullable=True)
    added_at: Mapped[str] = mapped_column(String, nullable=False)
    notified_at: Mapped[str | None] = mapped_column(String, nullable=True)
    done_at: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# family_overrides — runtime edits to family.py defaults (trip mode, updated weight, etc.)
# ---------------------------------------------------------------------------


class FamilyOverride(Base):
    __tablename__ = "family_overrides"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# api_usage — per-day Anthropic token counters for cost tracking
# ---------------------------------------------------------------------------


class ApiUsage(Base):
    __tablename__ = "api_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[str] = mapped_column(String, nullable=False, index=True)  # YYYY-MM-DD
    agent_id: Mapped[str | None] = mapped_column(String, nullable=True)
    model: Mapped[str] = mapped_column(String, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_creation_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# ---------------------------------------------------------------------------
# Lightweight trackers: документы, подписки, коммуналка, отключения света,
# сон родителей, ночная смена, реакции на еду
# ---------------------------------------------------------------------------


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    member: Mapped[str] = mapped_column(String, nullable=False)  # eugene/marina/matvey
    kind: Mapped[str] = mapped_column(String, nullable=False)    # passport/ВУ/military/insurance/visa
    number: Mapped[str | None] = mapped_column(String, nullable=True)
    issued_at: Mapped[str | None] = mapped_column(String, nullable=True)
    expires_at: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)


class Subscription(Base):
    __tablename__ = "subscriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String, nullable=False, default="UAH")
    billing_day: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # 1-28
    next_charge: Mapped[str | None] = mapped_column(String, nullable=True)
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)


class UtilityBill(Base):
    __tablename__ = "utility_bills"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # газ/свет/вода/интернет/квартплата
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String, nullable=False, default="UAH")
    paid_at: Mapped[str | None] = mapped_column(String, nullable=True)
    due_at: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)


class PowerOutage(Base):
    __tablename__ = "power_outages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[str] = mapped_column(String, nullable=False)
    ended_at: Mapped[str | None] = mapped_column(String, nullable=True)
    duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)


class OutageSchedule(Base):
    """График отключений ДТЭК по часам.
    Один row = один час одного дня одной линии дома.
    status: 'on' (свет есть весь час) /
            'off' (нет весь час) /
            'off_second_half' (вырубят во второй половине часа) /
            'on_second_half' (включат во второй половине часа).
    source: 'vision' (распарсено с фото) / 'channel' (ДТЭК TG) / 'manual'.
    """
    __tablename__ = "outage_schedule"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[str] = mapped_column(String, nullable=False, index=True)   # YYYY-MM-DD (Kyiv)
    line: Mapped[int] = mapped_column(Integer, nullable=False, default=1)   # 1 или 2
    hour: Mapped[int] = mapped_column(Integer, nullable=False)              # 0-23
    status: Mapped[str] = mapped_column(String, nullable=False)             # on/off/off_second_half/on_second_half
    source: Mapped[str] = mapped_column(String, nullable=False, default="vision")
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


class ParentSleep(Base):
    __tablename__ = "parent_sleep"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    member: Mapped[str] = mapped_column(String, nullable=False)  # eugene/marina
    bedtime: Mapped[str | None] = mapped_column(String, nullable=True)
    wake_time: Mapped[str | None] = mapped_column(String, nullable=True)
    quality: Mapped[str | None] = mapped_column(String, nullable=True)  # ok/awakened/bad
    date: Mapped[str] = mapped_column(String, nullable=False, index=True)


class NightShift(Base):
    __tablename__ = "night_shifts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[str] = mapped_column(String, nullable=False, index=True)
    on_duty: Mapped[str] = mapped_column(String, nullable=False)  # eugene/marina
    notes: Mapped[str | None] = mapped_column(String, nullable=True)


class FoodReaction(Base):
    __tablename__ = "food_reactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    food: Mapped[str] = mapped_column(String, nullable=False)
    first_tried_at: Mapped[str] = mapped_column(String, nullable=False)
    reaction: Mapped[str | None] = mapped_column(String, nullable=True)
    onset_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    severity: Mapped[str | None] = mapped_column(String, nullable=True)  # mild/moderate/severe
    notes: Mapped[str | None] = mapped_column(String, nullable=True)


class FamilyMode(Base):
    """Active modes: trip / sick / quiet. Loaded into context."""
    __tablename__ = "family_modes"
    name: Mapped[str] = mapped_column(String, primary_key=True)  # trip/sick/quiet
    enabled: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    payload: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    started_at: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[str | None] = mapped_column(String, nullable=True)


class AutomationRule(Base):
    """User-defined IF-THEN rules evaluated by scheduler every N minutes."""
    __tablename__ = "automation_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    condition: Mapped[str] = mapped_column(Text, nullable=False)  # JSON
    action: Mapped[str] = mapped_column(Text, nullable=False)  # JSON
    enabled: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    cooldown_min: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    last_fired_at: Mapped[str | None] = mapped_column(String, nullable=True)
    fired_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# user_rules
# ---------------------------------------------------------------------------


class UserRule(Base):
    __tablename__ = "user_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[str] = mapped_column(String, nullable=False)
    rule_type: Mapped[str] = mapped_column(
        String, nullable=False
    )  # 'classification'|'preference'|'restriction'
    pattern: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.tg_user_id"), nullable=True
    )
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


# ---------------------------------------------------------------------------
# agent_settings
# ---------------------------------------------------------------------------


class AgentSetting(Base):
    __tablename__ = "agent_settings"
    __table_args__ = (PrimaryKeyConstraint("agent_id", "key"),)

    agent_id: Mapped[str] = mapped_column(String, nullable=False)
    key: Mapped[str] = mapped_column(String, nullable=False)
    value: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


# ---------------------------------------------------------------------------
# event_log
# ---------------------------------------------------------------------------


class AgentAdvice(Base):
    """Совет агента, который потом можно сравнить с реальностью.

    Например Няня советует «уложить в 19:30 на 90 мин» — сохраняем как
    advice_type=nap_target, target_payload={target_time:"19:30",
    target_duration_min:90}. Через сутки evaluate сравнивает с реальной
    записью в Дневнике и проставляет outcome (hit / partial / miss).
    """
    __tablename__ = "agent_advice"
    __table_args__ = (Index("idx_advice_agent_given", "agent_id", "given_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[str] = mapped_column(String, nullable=False)
    advice_type: Mapped[str] = mapped_column(String, nullable=False)
    given_at: Mapped[str] = mapped_column(String, nullable=False)
    target_payload: Mapped[str] = mapped_column(Text, nullable=False)  # JSON
    evaluated_at: Mapped[str | None] = mapped_column(String, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)  # hit/partial/miss
    actual_payload: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON


class EventLog(Base):
    __tablename__ = "event_log"
    __table_args__ = (Index("idx_log_level_date", "level", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    level: Mapped[str] = mapped_column(String, nullable=False)
    agent_id: Mapped[str | None] = mapped_column(String, nullable=True)
    component: Mapped[str] = mapped_column(String, nullable=False)
    message: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


# ---------------------------------------------------------------------------
# external_health
# ---------------------------------------------------------------------------


class ExternalHealth(Base):
    __tablename__ = "external_health"

    service: Mapped[str] = mapped_column(String, primary_key=True)
    last_check_at: Mapped[str] = mapped_column(String, nullable=False)
    last_status: Mapped[str] = mapped_column(
        String, nullable=False
    )  # 'ok'|'degraded'|'down'
    last_error: Mapped[str | None] = mapped_column(String, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# ---------------------------------------------------------------------------
# family_members
# ---------------------------------------------------------------------------


class FamilyMember(Base):
    __tablename__ = "family_members"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    birthdate: Mapped[str | None] = mapped_column(String, nullable=True)
    weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    height_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    allergies: Mapped[str | None] = mapped_column(Text, nullable=True)
    chronic: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


# ---------------------------------------------------------------------------
# health_records
# ---------------------------------------------------------------------------


class HealthRecord(Base):
    __tablename__ = "health_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    member_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("family_members.id"), nullable=True
    )
    kind: Mapped[str] = mapped_column(
        String, nullable=False
    )  # 'symptom'|'medication'|'visit'|'vaccine'
    description: Mapped[str] = mapped_column(String, nullable=False)
    value: Mapped[str | None] = mapped_column(String, nullable=True)
    date: Mapped[str] = mapped_column(String, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# introduced_foods
# ---------------------------------------------------------------------------


class IntroducedFood(Base):
    __tablename__ = "introduced_foods"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    food: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    first_tried_at: Mapped[str] = mapped_column(String, nullable=False)
    times_tried: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    reaction: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# agents
# ---------------------------------------------------------------------------


class Agent(Base):
    __tablename__ = "agents"

    agent_id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    emoji: Mapped[str] = mapped_column(String, nullable=False)
    bot_token_env: Mapped[str] = mapped_column(String, nullable=False)
    zone: Mapped[str] = mapped_column(String, nullable=False)
    verbosity: Mapped[str] = mapped_column(
        String, nullable=False, default="on_demand"
    )  # 'silent'|'on_demand'|'proactive'
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="active"
    )  # 'active'|'archived'|'rolled_back'
    hired_at: Mapped[str] = mapped_column(String, nullable=False)
    archived_at: Mapped[str | None] = mapped_column(String, nullable=True)
    archive_path: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# agent_hiring_requests
# ---------------------------------------------------------------------------


class AgentHiringRequest(Base):
    __tablename__ = "agent_hiring_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    requester_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.tg_user_id"), nullable=True
    )
    proposed_id: Mapped[str] = mapped_column(String, nullable=False)
    proposed_name: Mapped[str] = mapped_column(String, nullable=False)
    requirements: Mapped[str] = mapped_column(Text, nullable=False)
    stage: Mapped[str] = mapped_column(
        String, nullable=False, default="interview"
    )  # 'interview'|'coding'|'pr_created'|'awaiting_manual'|'merged'|'deployed'|'cancelled'
    pr_url: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[str] = mapped_column(String, nullable=False)
    completed_at: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# agent_archive
# ---------------------------------------------------------------------------


class AgentArchive(Base):
    __tablename__ = "agent_archive"

    agent_id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    archived_at: Mapped[str] = mapped_column(String, nullable=False)
    archived_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.tg_user_id"), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(String, nullable=True)
    data_path: Mapped[str] = mapped_column(String, nullable=False)
    restorable_until: Mapped[str] = mapped_column(String, nullable=False)


class Vehicle(Base):
    __tablename__ = "vehicles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)  # "Dodge Dart"
    make: Mapped[str] = mapped_column(String, nullable=False)
    model: Mapped[str] = mapped_column(String, nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    engine_l: Mapped[float | None] = mapped_column(Float, nullable=True)
    fuel_type: Mapped[str] = mapped_column(String, nullable=False, default="бензин")
    tank_l: Mapped[float] = mapped_column(Float, nullable=False, default=60.0)
    avg_city_l_100: Mapped[float] = mapped_column(Float, nullable=False, default=11.5)
    avg_highway_l_100: Mapped[float] = mapped_column(Float, nullable=False, default=9.5)
    odometer_km: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    tank_remaining_l: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    factual_l_100: Mapped[float | None] = mapped_column(Float, nullable=True)  # learned from receipts
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


class Trip(Base):
    __tablename__ = "trips"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(Integer, ForeignKey("vehicles.id"), nullable=False)
    origin: Mapped[str] = mapped_column(String, nullable=False)
    destination: Mapped[str] = mapped_column(String, nullable=False)
    depart_at: Mapped[str] = mapped_column(String, nullable=False)
    return_at: Mapped[str | None] = mapped_column(String, nullable=True)
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fuel_estimate_l: Mapped[float | None] = mapped_column(Float, nullable=True)
    fuel_estimate_uah: Mapped[float | None] = mapped_column(Float, nullable=True)
    route_summary: Mapped[str | None] = mapped_column(String, nullable=True)  # JSON
    status: Mapped[str] = mapped_column(String, nullable=False, default="planned")  # planned/active/done/cancelled
    notes: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class FuelLog(Base):
    __tablename__ = "fuel_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(Integer, ForeignKey("vehicles.id"), nullable=False)
    station: Mapped[str | None] = mapped_column(String, nullable=True)  # WOG / OKKO / Укрнафта ...
    liters: Mapped[float] = mapped_column(Float, nullable=False)
    price_per_l: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_uah: Mapped[float | None] = mapped_column(Float, nullable=True)
    odometer_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    fuel_kind: Mapped[str | None] = mapped_column(String, nullable=True)  # A95 / A92 / дизель
    notes: Mapped[str | None] = mapped_column(String, nullable=True)
    receipt_path: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class SavedRoute(Base):
    __tablename__ = "saved_routes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)  # "дача", "бабушка"
    origin: Mapped[str] = mapped_column(String, nullable=False)
    destination: Mapped[str] = mapped_column(String, nullable=False)
    last_used_at: Mapped[str | None] = mapped_column(String, nullable=True)
    times_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class Parcel(Base):
    """Nova Poshta / other carrier parcel — auto-poll status until delivered."""
    __tablename__ = "parcels"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    carrier: Mapped[str] = mapped_column(String, nullable=False, default="nova_poshta")
    ttn: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)  # "памперсы Pampers"
    member: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str | None] = mapped_column(String, nullable=True)
    status_code: Mapped[str | None] = mapped_column(String, nullable=True)
    city_from: Mapped[str | None] = mapped_column(String, nullable=True)
    city_to: Mapped[str | None] = mapped_column(String, nullable=True)
    warehouse: Mapped[str | None] = mapped_column(String, nullable=True)
    weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_uah: Mapped[float | None] = mapped_column(Float, nullable=True)
    scheduled_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_checked_at: Mapped[str | None] = mapped_column(String, nullable=True)
    delivered_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class BabyPhoto(Base):
    __tablename__ = "baby_photos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    local_path: Mapped[str] = mapped_column(String, nullable=False)
    drive_file_id: Mapped[str | None] = mapped_column(String, nullable=True)
    caption: Mapped[str | None] = mapped_column(String, nullable=True)
    age_label: Mapped[str] = mapped_column(String, nullable=False)  # "6 мес"
    tags: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class FamilyFact(Base):
    """Free-form key/value facts the team should remember about people.
    e.g. ('matvey', 'аллергия', 'банан') or ('marina', 'любит', 'ромашковый чай').
    All agents read these as context."""
    __tablename__ = "family_facts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    member: Mapped[str] = mapped_column(String, nullable=False)  # eugene/marina/matvey/family
    key: Mapped[str] = mapped_column(String, nullable=False)     # 'аллергия' / 'любит' / 'не любит' / 'размер'
    value: Mapped[str] = mapped_column(String, nullable=False)
    source: Mapped[str | None] = mapped_column(String, nullable=True)  # 'manual' / 'devops' / 'auto'
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


class BabyState(Base):
    """Live snapshot of baby state (sleep, last feed, etc.) for fast automations."""
    __tablename__ = "baby_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sleeping_since: Mapped[str | None] = mapped_column(String, nullable=True)
    awake_since: Mapped[str | None] = mapped_column(String, nullable=True)
    last_feed_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_diaper_at: Mapped[str | None] = mapped_column(String, nullable=True)
    walking_since: Mapped[str | None] = mapped_column(String, nullable=True)
    walk_ended_at: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


class OAuthToken(Base):
    """OAuth-токены для внешних сервисов (Spotify и т.п.).
    Ключ — provider ('spotify'). Хранятся в БД чтобы пережить перезапуск."""
    __tablename__ = "oauth_tokens"
    provider: Mapped[str] = mapped_column(String, primary_key=True)
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[int] = mapped_column(Integer, nullable=False)  # UNIX timestamp
    scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronMessage(Base):
    """Persistent conversation history for Altron (survives restarts).

    Content is JSON-encoded — dict/list content блоков сохраняем как есть.
    Индексом по (chat_id, id desc) достаём последние N быстро.
    """
    __tablename__ = "altron_messages"
    __table_args__ = (
        Index("idx_altron_msgs_chat_id", "chat_id", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # BigInteger — Telegram supergroup chat_id -100... (13+ digits) не влезает
    # в 32-bit INTEGER (Postgres). SQLite игнорирует, но при миграции сломает.
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False)  # user/assistant
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronReminder(Base):
    """Повторяющиеся напоминания Альтрона.

    schedule формат (простой):
      - «daily 09:00»
      - «weekly Mon 08:00»  (Mon/Tue/Wed/Thu/Fri/Sat/Sun)
      - «monthly 25 09:00»
    """
    __tablename__ = "altron_reminders"
    __table_args__ = (
        Index("idx_altron_reminders_enabled", "enabled"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    schedule: Mapped[str] = mapped_column(String, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_fired_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronStockItem(Base):
    """Трекинг регулярных покупок семьи (памперсы, смесь, кофе и т.п.).
    typical_frequency_days — как часто обычно покупают (юзер настраивает).
    """
    __tablename__ = "altron_stock_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    typical_frequency_days: Mapped[int] = mapped_column(Integer, nullable=False, default=14)
    typical_qty: Mapped[str | None] = mapped_column(String, nullable=True)
    last_purchased_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_reminded_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronLongMemory(Base):
    """Долговременные заметки Альтрона с embedding-ами для семантического
    поиска. content — сам факт, embedding_json — Gemini text-embedding-004
    вектор (768 float, сериализован как JSON-массив)."""
    __tablename__ = "altron_long_memory"
    __table_args__ = (
        Index("idx_altron_longmem_chat_kind", "chat_id", "kind"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # decision/preference/fact/event
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronPrescription(Base):
    """Курс лекарств для члена семьи с расписанием доз.

    times_of_day — CSV из HH:MM ('09:00,21:00' = 2 раза в день).
    doses_taken — CSV из ISO-timestamp'ов принятых доз (для истории и
    отчётности педиатру).
    """
    __tablename__ = "altron_prescriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    member: Mapped[str] = mapped_column(String, nullable=False)  # matvey/eugene/marina
    name: Mapped[str] = mapped_column(String, nullable=False)
    dose_text: Mapped[str] = mapped_column(String, nullable=False)  # '2.5 мл', '1 таб'
    times_of_day: Mapped[str] = mapped_column(String, nullable=False)  # '09:00,21:00'
    start_date: Mapped[str] = mapped_column(String, nullable=False)
    end_date: Mapped[str] = mapped_column(String, nullable=False)
    doses_taken: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_reminded_at: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronAnniversary(Base):
    """Дни рождения и годовщины. Хранятся день+месяц (год необязателен —
    иногда неважен для др знакомых)."""
    __tablename__ = "altron_anniversaries"
    __table_args__ = (
        Index("idx_altron_anniv_md", "month", "day"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # birthday/anniversary/other
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    day: Mapped[int] = mapped_column(Integer, nullable=False)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronHabit(Base):
    """Ежедневные / периодические привычки со streak-счётчиком."""
    __tablename__ = "altron_habits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    every_n_days: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    streak_current: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    streak_best: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_completed_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronExpense(Base):
    """Лёгкий трекинг трат без бухгалтерии. Одна строка = одна покупка."""
    __tablename__ = "altron_expenses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    amount_uah: Mapped[float] = mapped_column(Float, nullable=False)
    category: Mapped[str] = mapped_column(String, nullable=False)  # products/fuel/pharmacy/entertainment/utilities/other
    description: Mapped[str | None] = mapped_column(String, nullable=True)
    who: Mapped[str | None] = mapped_column(String, nullable=True)  # eugene/marina/family
    date: Mapped[str] = mapped_column(String, nullable=False, index=True)


class AltronChecklist(Base):
    """Простой чек-лист. items_json — JSON-массив [{"text": "...", "done": false}]."""
    __tablename__ = "altron_checklists"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    items_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AltronTimeCapsule(Base):
    """Сообщения самим себе / Матвею в будущее."""
    __tablename__ = "altron_time_capsules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    to_whom: Mapped[str] = mapped_column(String, nullable=False)  # matvey/family/self
    message: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_date: Mapped[str] = mapped_column(String, nullable=False, index=True)
    author: Mapped[str | None] = mapped_column(String, nullable=True)
    delivered: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
