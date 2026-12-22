"""Tests for saved plugin aliases supplied by installed extensions."""

from importlib.metadata import EntryPoint

import pytest

from stoner_measurement.core import plugin_aliases
from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.trace.dummy import DummyPlugin

_OLD_CLASS = "old_package.trace:OldTrace"
_NEW_CLASS = "stoner_measurement.plugins.trace.dummy:DummyPlugin"


@pytest.fixture
def register_aliases(monkeypatch):
    """Supply isolated entry-point metadata for a single test."""
    def register(*destinations):
        aliases = [
            EntryPoint(_OLD_CLASS.replace(":", "."), destination, "stoner_measurement.plugin_aliases")
            for destination in destinations
        ]
        monkeypatch.setattr(plugin_aliases, "entry_points", lambda group: aliases)
        plugin_aliases._registered_aliases.cache_clear()

    yield register
    plugin_aliases._registered_aliases.cache_clear()


def test_from_json_restores_and_resaves_with_the_canonical_class(qapp, register_aliases):
    register_aliases(_NEW_CLASS)

    restored = BasePlugin.from_json({"class": _OLD_CLASS, "instance_name": "restored_trace"})

    assert isinstance(restored, DummyPlugin)
    assert restored.instance_name == "restored_trace"
    assert restored.to_json()["class"] == _NEW_CLASS


def test_conflicting_registrations_identify_the_saved_step(register_aliases):
    register_aliases(_NEW_CLASS, "another_extension:OtherTrace")

    with pytest.raises(ImportError, match="conflicting aliases") as error:
        BasePlugin.from_json({"class": _OLD_CLASS, "instance_name": "conflicting_trace"})

    assert "'conflicting_trace'" in str(error.value)
    assert _OLD_CLASS in str(error.value)
    assert _NEW_CLASS in str(error.value)
    assert "another_extension:OtherTrace" in str(error.value)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
