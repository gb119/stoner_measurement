"""Discovery and ownership contracts for controller providers."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from stoner_measurement.core import controller_providers
from stoner_measurement.core.controller_providers import (
    ControllerInstance,
    ControllerProvider,
    ControllerRegistry,
    ControllerUnavailable,
)


def test_discovery_isolates_broken_entries_and_rejects_ambiguous_external_ids(monkeypatch):
    create = Mock()
    bundled = ControllerProvider("stoner.test", "Bundled", create)
    external = ControllerProvider("external.test", "External", create)
    duplicate = replace(external, provider_id="duplicate.test")

    def entry(name, *, descriptor=None, error=None):
        return SimpleNamespace(name=name, load=Mock(return_value=descriptor, side_effect=error))

    entries = [
        entry(bundled.provider_id, descriptor=bundled),
        entry(bundled.provider_id, descriptor=replace(bundled, name="Imposter")),
        entry(external.provider_id, descriptor=lambda: external),
        entry(duplicate.provider_id, descriptor=duplicate),
        entry(duplicate.provider_id, descriptor=duplicate),
        entry("absent.test", error=ModuleNotFoundError("missing SDK")),
        entry("newer.test", descriptor=replace(external, provider_id="newer.test", api_version=2)),
    ]
    monkeypatch.setattr(
        controller_providers.importlib.metadata, "entry_points", lambda **_: entries
    )
    registry = ControllerRegistry((bundled,))
    registry.discover()

    create.assert_not_called()
    assert registry.provider(bundled.provider_id) is bundled
    assert registry.provider(external.provider_id) is external
    assert registry.provider(duplicate.provider_id) is None
    assert registry.provider("newer.test") is None
    assert len(registry.diagnostics) == 4


def test_lookup_and_shutdown_keep_independent_instances_separate():
    first = SimpleNamespace(shutdown=Mock())
    second = SimpleNamespace(shutdown=Mock(side_effect=RuntimeError("shutdown fault")))
    create = Mock(side_effect=[first, RuntimeError("factory fault"), second])
    provider = ControllerProvider("external.test", "External", create)
    registry = ControllerRegistry((provider,))
    registry.start(
        (
            ControllerInstance("first", provider.provider_id),
            ControllerInstance("failed", provider.provider_id),
            ControllerInstance("second", provider.provider_id),
        )
    )

    assert registry.require("first", SimpleNamespace) is first
    assert registry.context.require("second", SimpleNamespace) is second
    with pytest.raises(ControllerUnavailable, match="factory fault"):
        registry.require("failed", SimpleNamespace)
    with pytest.raises(ControllerUnavailable, match="does not provide"):
        registry.require("first", str)

    registry.shutdown()
    registry.shutdown()
    first.shutdown.assert_called_once_with()
    second.shutdown.assert_called_once_with()
    assert any("shutdown fault" in message for message in registry.diagnostics)
    with pytest.raises(ControllerUnavailable, match="No controller instance"):
        registry.require("first", SimpleNamespace)
