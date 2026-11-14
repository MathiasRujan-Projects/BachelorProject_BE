"""One measured value, with where it came from and whether it is still current."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class Fact:
    """A single snapshot field.

    ``value is None`` means the field is not usable. ``reason`` says why
    (``not_reported``, ``stale``, ``leading``, and so on). A number is never
    filled in to replace a missing measurement.
    """

    value: Any
    source: str
    fresh: bool
    reason: Optional[str] = None
    age_s: Optional[float] = None
    observed_utc: Optional[str] = None

    def public(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "source": self.source,
            "fresh": self.fresh,
            "reason": self.reason,
            "age_s": self.age_s,
            "observed_utc": self.observed_utc,
        }


def missing(reason: str, source: str = "missing") -> Fact:
    return Fact(value=None, source=source, fresh=False, reason=reason)


def reading(
    value: Any,
    source: str,
    *,
    fresh: bool = True,
    reason: Optional[str] = None,
    age_s: Optional[float] = None,
    observed_utc: Optional[str] = None,
) -> Fact:
    return Fact(
        value=value,
        source=source,
        fresh=fresh,
        reason=reason,
        age_s=age_s,
        observed_utc=observed_utc,
    )


def quotable(fact: Fact) -> bool:
    """True when the answer may quote ``value`` as current."""
    return bool(fact.fresh and fact.value is not None)
