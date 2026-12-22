"""Load and save /etc/ezui/config.yaml."""

import logging
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from pydantic import BaseModel, Field, field_validator, model_validator

from ezui import paths
from ezui.core import files

_NAME = re.compile(r"^[A-Za-z0-9_]+$")
_UPDATE_TIME = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
UPDATE_CADENCES = ("daily", "weekly", "monthly", "custom")
UPDATE_MONTH_DAYS = tuple(str(day) for day in range(1, 29)) + ("last",)
UPDATE_UNITS = ("days", "weeks", "months")
UPDATE_INTERVALS = tuple(range(1, 7))
_CONFIG_LOCK = threading.RLock()
_SENSITIVE = re.compile(r"(passw|passwd|passphrase|secret|token|key|psk)", re.IGNORECASE)
log = logging.getLogger(__name__)


def validate_update_cadence(value: str) -> str:
    if not isinstance(value, str) or value not in UPDATE_CADENCES:
        raise ValueError("auto_update_cadence must be daily, weekly, monthly, or custom")
    return value


def validate_update_time(value: str) -> str:
    if not isinstance(value, str) or not _UPDATE_TIME.fullmatch(value):
        raise ValueError("auto_update_time must be HH:MM")
    return value


def validate_update_weekday(value: str) -> str:
    if not isinstance(value, str) or value not in WEEKDAYS:
        raise ValueError("auto_update_weekday must be a weekday")
    return value


def validate_update_month_day(value: str) -> str:
    if not isinstance(value, str) or value not in UPDATE_MONTH_DAYS:
        raise ValueError("auto_update_month_day must be 1-28 or last")
    return value


def validate_update_unit(value: str) -> str:
    if not isinstance(value, str) or value not in UPDATE_UNITS:
        raise ValueError("auto_update_unit must be days, weeks, or months")
    return value


def validate_update_interval(value) -> int:
    if isinstance(value, bool):
        raise ValueError("auto_update_interval must be 1-6")
    if isinstance(value, str):
        if value not in {"1", "2", "3", "4", "5", "6"}:
            raise ValueError("auto_update_interval must be 1-6")
        value = int(value)
    if type(value) is not int or not 1 <= value <= 6:
        raise ValueError("auto_update_interval must be 1-6")
    return value


def validate_update_anchor(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("auto_update_anchor must be YYYY-MM-DD")
    if value == "":
        return value
    from datetime import date

    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("auto_update_anchor must be YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise ValueError("auto_update_anchor must be YYYY-MM-DD")
    return value


def validate_update_schedule(
    cadence: str,
    time: str,
    weekday: str,
    month_day: str = "1",
    unit: str = "days",
    interval=1,
    anchor: str = "",
) -> tuple[str, str, str, str, str, int, str]:
    return (
        validate_update_cadence(cadence),
        validate_update_time(time),
        validate_update_weekday(weekday),
        validate_update_month_day(month_day),
        validate_update_unit(unit),
        validate_update_interval(interval),
        validate_update_anchor(anchor),
    )


class Config(BaseModel):
    model_config = {"extra": "forbid"}

    version: int = 1
    listen_interfaces: list[str] = Field(default_factory=lambda: ["lan"])
    port: int = Field(default=80, ge=1, le=65535)
    luci_port: int = Field(default=8080, ge=1, le=65535)
    wan_zone: str = "wan"
    session_minutes: int = Field(default=60, ge=1, le=1440)
    admin_users: list[str] = Field(default_factory=lambda: ["root"])
    devel_unauth: bool = False
    week_start: str = "mon"
    ai_descriptions: bool = True
    trusted_rebind_domains: bool = False
    cast_discovery: bool = False
    auto_update: bool = False
    auto_update_cadence: str = "daily"
    auto_update_time: str = "04:00"
    auto_update_weekday: str = "mon"
    auto_update_month_day: str = "1"
    auto_update_unit: str = "days"
    auto_update_interval: int = Field(default=1, ge=1, le=6)
    auto_update_anchor: str = ""

    @field_validator("week_start")
    @classmethod
    def week(cls, value: str) -> str:
        if value not in {"sun", "mon"}:
            raise ValueError("week_start must be sun or mon")
        return value

    @field_validator("auto_update_cadence")
    @classmethod
    def update_cadence(cls, value: str) -> str:
        return validate_update_cadence(value)

    @field_validator("auto_update_time")
    @classmethod
    def update_time(cls, value: str) -> str:
        return validate_update_time(value)

    @field_validator("auto_update_weekday")
    @classmethod
    def update_weekday(cls, value: str) -> str:
        return validate_update_weekday(value)

    @field_validator("auto_update_month_day")
    @classmethod
    def update_month_day(cls, value: str) -> str:
        return validate_update_month_day(value)

    @field_validator("auto_update_unit")
    @classmethod
    def update_unit(cls, value: str) -> str:
        return validate_update_unit(value)

    @field_validator("auto_update_interval", mode="before")
    @classmethod
    def update_interval(cls, value):
        return validate_update_interval(value)

    @field_validator("auto_update_anchor")
    @classmethod
    def update_anchor(cls, value: str) -> str:
        return validate_update_anchor(value)

    @field_validator("listen_interfaces", "admin_users")
    @classmethod
    def names(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("must not be empty")
        for item in value:
            if not _NAME.fullmatch(item):
                raise ValueError(f"bad name: {item}")
        return value

    @field_validator("wan_zone")
    @classmethod
    def zone(cls, value: str) -> str:
        if not _NAME.fullmatch(value):
            raise ValueError("bad zone name")
        return value

    @model_validator(mode="after")
    def ports_differ(self) -> "Config":
        if self.port == self.luci_port:
            raise ValueError("port and luci_port must differ")
        return self


def config_path():
    return paths.config_dir() / "config.yaml"


@contextmanager
def ownership() -> Iterator[None]:
    """Hold the config RMW lock. Lock order is policy, config, then UCI."""
    from ezui.core import parental

    with parental.policy_ownership(), _CONFIG_LOCK:
        yield


def load() -> Config:
    path = config_path()
    try:
        data = files.read_yaml(path)
    except FileNotFoundError:
        return Config()
    if data is None:
        return Config()
    return Config.model_validate(data)


def _config_value(field: str, value) -> str:
    if _SENSITIVE.search(field):
        return "<redacted>"
    text = repr(value)
    return text if len(text) <= 300 else text[:297] + "..."


def save(cfg: Config) -> None:
    from ezui.core import uci

    with ownership(), uci.application_guard([]):
        try:
            old = load()
        except Exception as exc:
            log.warning("config previous state unavailable (%s)", type(exc).__name__)
            old = None
        try:
            paths.config_dir().mkdir(parents=True, exist_ok=True)
            files.write_yaml_atomic(config_path(), cfg.model_dump())
        except OSError as exc:
            log.warning("config save failed: %s (%s)", config_path(), type(exc).__name__)
            raise
        if old is None:
            log.info("config saved: %s (previous state unavailable)", config_path())
            return
        before = old.model_dump()
        after = cfg.model_dump()
        changes = []
        for field in sorted(set(before) | set(after)):
            if before.get(field) == after.get(field):
                continue
            changes.append(
                f"{field}: {_config_value(field, before.get(field))} -> "
                f"{_config_value(field, after.get(field))}"
            )
        if changes:
            log.info("config saved: %s: %s", config_path(), "; ".join(changes))
