from __future__ import annotations

import logging

import pytest

from src.api.config import get_settings
from src.api.telemetry import configure_telemetry

EXPORTER = "azure.monitor.opentelemetry.exporter"


@pytest.fixture
def exporter_logger():
    """The logger that reports each successful send, at its unconfigured level."""
    parent = logging.getLogger(EXPORTER)
    level = parent.level
    parent.setLevel(logging.INFO)
    yield logging.getLogger(f"{EXPORTER}.export._base")
    parent.setLevel(level)


def test_exporter_success_messages_are_not_logged(exporter_logger):
    """Each one would be exported as telemetry, which logs another."""
    settings = get_settings().model_copy(update={"telemetry_enabled": False})

    configure_telemetry(settings)

    assert not exporter_logger.isEnabledFor(logging.INFO)
    assert exporter_logger.isEnabledFor(logging.WARNING)
