from datetime import datetime, timezone
import os
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def uid():
    return uuid4().hex


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Agency(Base):
    __tablename__ = "sp_agencies"
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    password: Mapped[str | None] = mapped_column(Text)


class AgencySettings(Base):
    __tablename__ = "sp_agency_settings"
    agency_id: Mapped[str] = mapped_column(ForeignKey("sp_agencies.id"), primary_key=True)
    hourly_rate: Mapped[int | None]
    deposit_bps: Mapped[int]


class Login(Base):
    __tablename__ = "sp_sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    agency: Mapped[str] = mapped_column(ForeignKey("sp_agencies.id"))
    expires: Mapped[datetime] = mapped_column(DateTime)


class Project(Base):
    __tablename__ = "sp_projects"
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    owner: Mapped[str] = mapped_column(ForeignKey("sp_agencies.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    client: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254))
    agreement: Mapped[str] = mapped_column(Text, default="")
    new_request: Mapped[str] = mapped_column(Text, default="")


class AgreementInterview(Base):
    __tablename__ = "sp_agreement_interviews"
    project_id: Mapped[str] = mapped_column(ForeignKey("sp_projects.id"), primary_key=True)
    brief: Mapped[str] = mapped_column(Text, default="")
    answers: Mapped[dict] = mapped_column(JSON, default=dict)
    suggestions: Mapped[dict] = mapped_column(JSON, default=dict)
    label: Mapped[str] = mapped_column(Text, default="")
    draft: Mapped[str] = mapped_column(Text, default="")


class AgreementVersion(Base):
    __tablename__ = "sp_agreement_versions"
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("sp_projects.id"), index=True)
    body: Mapped[str] = mapped_column(Text)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)
    accepted: Mapped[datetime | None] = mapped_column(DateTime)
    superseded: Mapped[bool] = mapped_column(default=False)




class Change(Base):
    __tablename__ = "sp_changes"
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("sp_projects.id"), index=True)
    agreement: Mapped[str] = mapped_column(Text)
    new_request: Mapped[str] = mapped_column(Text)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)
    lines: Mapped[list] = mapped_column(JSON)
    label: Mapped[str] = mapped_column(String(120))
    state: Mapped[str] = mapped_column(String(24), default="draft")
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    expires: Mapped[datetime | None] = mapped_column(DateTime)
    acceptance: Mapped[dict | None] = mapped_column(JSON)
    attempt_id: Mapped[str | None] = mapped_column(String(32), unique=True)
    customer: Mapped[str | None] = mapped_column(String(128))
    invoice: Mapped[str | None] = mapped_column(String(128), unique=True)
    item: Mapped[str | None] = mapped_column(String(128))
    invoice_url: Mapped[str | None] = mapped_column(Text)
    payment_state: Mapped[str] = mapped_column(String(24), default="unpaid")


class QuoteTerms(Base):
    __tablename__ = "sp_quote_terms"
    change_id: Mapped[str] = mapped_column(ForeignKey("sp_changes.id"), primary_key=True)
    deposit_bps: Mapped[int]


class QuoteConversation(Base):
    __tablename__ = "sp_quote_conversations"
    change_id: Mapped[str] = mapped_column(ForeignKey("sp_changes.id"), primary_key=True)
    browser: Mapped[str] = mapped_column(String(64), primary_key=True)
    budget: Mapped[str] = mapped_column(String(20), default="")
    required: Mapped[list] = mapped_column(JSON, default=list)
    turns: Mapped[list] = mapped_column(JSON, default=list)
    offer: Mapped[dict | None] = mapped_column(JSON)


class Counteroffer(Base):
    __tablename__ = "sp_counteroffers"
    change_id: Mapped[str] = mapped_column(ForeignKey("sp_changes.id"), primary_key=True)
    budget: Mapped[int]
    note: Mapped[str] = mapped_column(Text)


class Event(Base):
    __tablename__ = "sp_stripe_events"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    change_id: Mapped[str] = mapped_column(ForeignKey("sp_changes.id"))
    kind: Mapped[str] = mapped_column(String(80))
    created: Mapped[datetime] = mapped_column(DateTime, default=now)


database = os.getenv("DATABASE_URL", "sqlite:///scopepay-event.db")
if database.startswith(("postgres://", "postgresql://")):
    database = "postgresql+psycopg://" + database.split("://", 1)[1]
engine = create_engine(database, pool_pre_ping=True, hide_parameters=True)
Session = sessionmaker(engine, expire_on_commit=False)
