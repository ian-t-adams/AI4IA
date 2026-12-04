"""Reserved thin R1 admission boundary; no evidence contents are reviewed yet."""

from typing import NoReturn

SCHEMA_ID = "ai4ia-thin-r1-readiness/v1"


class ThinR1Unavailable(ValueError):
    pass


def require_ready() -> NoReturn:
    """Legacy sidecar readiness is necessary but cannot qualify a thin revision."""
    raise ThinR1Unavailable("thin-r1-readiness-unavailable")
