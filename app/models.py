from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetimes on every backend (SQLite drops tzinfo)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc) if value is not None else None

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc) if value is not None else None  # PostgreSQL returns the session zone


ROLES = ("admin", "member", "viewer")
VEHICLE_TYPES = ("copter", "heli", "plane", "rover", "boat", "sub", "blimp", "tracker")
VEHICLE_STATUSES = ("active", "pending")  # pending: created by an upload, not yet confirmed by a person
FILE_KINDS = ("bin", "tlog", "video", "photo", "artifact", "other")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("oidc_issuer", "oidc_subject"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    oidc_issuer: Mapped[str] = mapped_column(String(255))
    oidc_subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(320), default="")
    display_name: Mapped[str] = mapped_column(String(255), default="")
    role: Mapped[str] = mapped_column(String(16), default="viewer")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Vehicle(Base):
    __tablename__ = "vehicles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    vehicle_type: Mapped[str | None] = mapped_column(String(16), nullable=True)  # one of VEHICLE_TYPES
    image_key: Mapped[str | None] = mapped_column(String(255), nullable=True)  # storage key of the picture
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    tokens: Mapped[list["UploadToken"]] = relationship(back_populates="vehicle", cascade="all, delete-orphan")
    support: Mapped["VehicleSupport | None"] = relationship(back_populates="vehicle", cascade="all, delete-orphan",
                                                            uselist=False)
    autopilots: Mapped[list["VehicleAutopilot"]] = relationship(
        back_populates="vehicle", cascade="all, delete-orphan", order_by="VehicleAutopilot.first_seen")


class VehicleSupport(Base):
    """The vehicle's entry in SupportProxy: its ports and (encrypted) passphrase."""

    __tablename__ = "vehicle_support"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    port1: Mapped[int] = mapped_column(Integer)  # the vehicle's MAVLink port
    port2: Mapped[int] = mapped_column(Integer)  # the engineer's port, and the entry's id in SupportProxy
    video_ports: Mapped[list] = mapped_column(JSON, default=list)
    passphrase_enc: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    vehicle: Mapped["Vehicle"] = relationship(back_populates="support")


class VehicleAutopilot(Base):
    """An autopilot (STM32 CPU id) seen on a vehicle. A vehicle may have several over its life."""

    __tablename__ = "vehicle_autopilots"
    __table_args__ = (UniqueConstraint("vehicle_id", "cpu_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    cpu_id: Mapped[str] = mapped_column(String(64), index=True)  # e.g. "0034002B 32385110 31333631"
    board: Mapped[str] = mapped_column(String(64), default="")  # e.g. "CubeOrange"
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    vehicle: Mapped[Vehicle] = relationship(back_populates="autopilots")


class UploadToken(Base):
    """Upload-only credential. Only a SHA-256 hash is stored.

    Bound to one vehicle, or (``vehicle_id`` NULL) usable for any folder: an upload for an unknown
    vehicle name then creates a *pending* vehicle that a person confirms on the dashboard."""

    __tablename__ = "upload_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"), index=True, nullable=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)

    vehicle: Mapped[Vehicle | None] = relationship(back_populates="tokens")


class Flight(Base):
    __tablename__ = "flights"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    start_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    end_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    track: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # simplified GeoJSON
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    vehicle: Mapped[Vehicle] = relationship()
    files: Mapped[list["File"]] = relationship(back_populates="flight")


class File(Base):
    __tablename__ = "files"
    __table_args__ = (UniqueConstraint("vehicle_id", "path"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    flight_id: Mapped[int | None] = mapped_column(ForeignKey("flights.id"), nullable=True, index=True)
    path: Mapped[str] = mapped_column(String(1024))  # logical path: folder/name
    kind: Mapped[str] = mapped_column(String(16), default="other")
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    storage_key: Mapped[str] = mapped_column(String(255), unique=True)
    uploader: Mapped[str] = mapped_column(String(255), default="")  # "token:<id>" / "user:<id>" / "processor:<name>"
    meta: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    # provenance, for derived files
    parent_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    processor_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    processor_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chain_depth: Mapped[int] = mapped_column(Integer, default=0)

    vehicle: Mapped[Vehicle] = relationship()
    flight: Mapped[Flight | None] = relationship(back_populates="files")
    jobs: Mapped[list["Job"]] = relationship(back_populates="file", cascade="all, delete-orphan")

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def folder(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""

    @property
    def is_derived(self) -> bool:
        return bool(self.processor_name)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("vehicle_id", "input_sha256", "processor", "processor_hash"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(Integer)
    input_sha256: Mapped[str] = mapped_column(String(64))
    processor: Mapped[str] = mapped_column(String(128), index=True)
    processor_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued running done failed stale
    job_class: Mapped[str] = mapped_column(String(8), default="light")
    depth: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    log: Mapped[str] = mapped_column(Text, default="")

    file: Mapped[File] = relationship(back_populates="jobs")


class UploadSession(Base):
    __tablename__ = "upload_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    token_id: Mapped[int | None] = mapped_column(ForeignKey("upload_tokens.id"), nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    path: Mapped[str] = mapped_column(String(1024))
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    received: Mapped[int] = mapped_column(BigInteger, default=0)
    meta: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class KV(Base):
    """Small key/value table (setup token hash etc.)."""

    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
