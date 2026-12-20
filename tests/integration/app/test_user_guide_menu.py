"""The Help menu and F1 share the offline guide action."""

from importlib.metadata import EntryPoint
from pathlib import Path
from types import SimpleNamespace

import pytest
from qtpy.QtCore import Qt

import stoner_measurement.app as app_module
from stoner_measurement import user_guide


def test_menu_and_f1_open_user_guide(managed_measurement_app, monkeypatch, qtbot):
    calls = []
    monkeypatch.setattr(app_module, "open_user_guide", lambda: calls.append(True))
    app = managed_measurement_app()
    app.show()
    app.activateWindow()
    help_menu = next(a.menu() for a in app.menuBar().actions() if a.text() == "&Help")
    assert app._act_user_guide in help_menu.actions()
    app._act_user_guide.trigger()
    assert calls == [True]
    qtbot.waitUntil(app.isActiveWindow)
    qtbot.keyClick(app, Qt.Key.Key_F1)
    assert calls == [True, True]


def test_guide_launch_error_is_reported(managed_measurement_app, monkeypatch):
    def fail():
        raise OSError("Guide unavailable")

    messages = []
    monkeypatch.setattr(app_module, "open_user_guide", fail)
    monkeypatch.setattr(app_module.QMessageBox, "warning", lambda *args: messages.append(args))
    app = managed_measurement_app()
    app._act_user_guide.trigger()
    assert messages[0][1:] == ("User Guide", "Guide unavailable")


@pytest.mark.parametrize(
    ("platform", "with_chm", "filename"),
    [
        ("win32", True, "guide.chm"),
        ("win32", False, "guide.html"),
        ("linux", True, "guide.html"),
    ],
)
def test_extension_guide_opens_without_configured_controller(
    managed_measurement_app, monkeypatch, tmp_path, platform, with_chm, filename
):
    module = f"fake_extension_help_{platform}_{int(with_chm)}"
    package = tmp_path / module
    package.mkdir()
    (package / "__init__.py").write_text('GUIDE_TITLE = "Example Controller"\n', encoding="utf-8")
    (package / "guide.html").write_text("<h1>Offline guide</h1>", encoding="utf-8")
    if with_chm:
        (package / "guide.chm").write_bytes(b"ITSFcompiled guide")
    entry = EntryPoint(
        "example.controller", f"{module}:GUIDE_TITLE", user_guide.EXTENSION_GUIDE_GROUP
    )
    entry_points = user_guide.importlib.metadata.entry_points
    registered = [entry]

    def installed_entries(**kwargs):
        if kwargs.get("group") == user_guide.EXTENSION_GUIDE_GROUP:
            return registered.copy()
        return entry_points(**kwargs)

    def open_browser(uri):
        browser.append(uri)
        return True

    browser = []
    windows_help = []
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(user_guide, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(user_guide.importlib.metadata, "entry_points", installed_entries)
    monkeypatch.setattr(app_module, "configured_controller_instances", lambda *_: ())
    monkeypatch.setattr(user_guide, "user_cache_path", lambda *_a, **_kw: tmp_path / "cache")
    monkeypatch.setattr(user_guide.webbrowser, "open", open_browser)
    monkeypatch.setattr(user_guide.os, "startfile", windows_help.append, raising=False)
    app = managed_measurement_app()
    help_menu = next(a.menu() for a in app.menuBar().actions() if a.text() == "&Help")
    extension_menu = next(a.menu() for a in help_menu.actions() if a.text() == "Extension &Guides")
    [guide_action] = extension_menu.actions()
    assert guide_action.text() == "Example Controller"
    guide_action.trigger()
    [cached_guide] = (tmp_path / "cache" / "help").glob(f"*/{filename}")
    assert cached_guide.read_bytes() == (package / filename).read_bytes()
    if filename == "guide.chm":
        assert not browser
        assert [Path(path) for path in windows_help] == [cached_guide]
    else:
        assert not windows_help
        assert browser == [cached_guide.as_uri()]

    registered.clear()
    app_without_extension = managed_measurement_app()
    help_menu = next(
        a.menu() for a in app_without_extension.menuBar().actions() if a.text() == "&Help"
    )
    assert all(a.text() != "Extension &Guides" for a in help_menu.actions())


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
