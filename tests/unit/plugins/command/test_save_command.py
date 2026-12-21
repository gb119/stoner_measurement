"""Tests for SaveCommand."""

from __future__ import annotations

from math import isnan
from types import SimpleNamespace

import pytest

from stoner_measurement.core.validation import ValidationError
from stoner_measurement.plugins.command import SaveCommand
from stoner_measurement.plugins.command.save import _flatten_to_metadata


def _set_collected_state_data(counter, values: list[float]) -> None:
    """Install representative collected scan data on a state plugin."""
    import pandas as pd

    from stoner_measurement.core import COLUMN_ROLE_Y, COLUMN_ROLE_Z, TraceData

    frame = pd.DataFrame(
        {
            "x": values,
            "iteration": range(len(values)),
            "stage": [0] * len(values),
            "signal": values,
        }
    )
    counter._data = TraceData(  # noqa: SLF001
        frame,
        column_roles={
            "iteration": COLUMN_ROLE_Z,
            "stage": COLUMN_ROLE_Z,
            "signal": COLUMN_ROLE_Y,
        },
        names={"x": counter.state_name, "signal": "Signal"},
        units={"x": counter.units},
    )


# ---------------------------------------------------------------------------
# SaveCommand
# ---------------------------------------------------------------------------


class TestSaveCommand:
    def test_flattened_metadata_sorts_dictionary_keys_but_preserves_list_order(self):
        metadata = {
            "z_plugin": {"z_field": 2, "a_field": 1},
            "sequence": ["z_plugin", "a_plugin"],
            "a_plugin": {"instance_name": "a_plugin"},
        }

        assert _flatten_to_metadata(metadata) == [
            "a_plugin.instance_name{str}='a_plugin'",
            "sequence[0]{str}='z_plugin'",
            "sequence[1]{str}='a_plugin'",
            "z_plugin.a_field{int}=1",
            "z_plugin.z_field{int}=2",
        ]

    def test_name(self, qapp):
        assert SaveCommand().name == "Save"

    def test_plugin_type(self, qapp):
        assert SaveCommand().plugin_type == "command"

    def test_has_lifecycle_true_for_per_run_save_session(self, qapp):
        assert SaveCommand().has_lifecycle is True

    def test_default_path_expr(self, qapp):
        assert SaveCommand().path_expr == "'data/output.txt'"

    def test_to_json_includes_path_expr(self, qapp):
        cmd = SaveCommand()
        cmd.path_expr = "'my/path.txt'"
        d = cmd.to_json()
        assert d["path_expr"] == "'my/path.txt'"

    def test_restore_from_json(self, qapp):
        from stoner_measurement.plugins.base_plugin import BasePlugin

        cmd = SaveCommand()
        cmd.path_expr = "'run/output.txt'"
        restored = BasePlugin.from_json(cmd.to_json())
        assert isinstance(restored, SaveCommand)
        assert restored.path_expr == "'run/output.txt'"

    def test_config_widget_returns_widget(self, qapp):
        from qtpy.QtWidgets import QWidget

        assert isinstance(SaveCommand().config_widget(), QWidget)

    def test_config_widget_updates_path_expr(self, qapp):
        from qtpy.QtWidgets import QLineEdit

        cmd = SaveCommand()
        widget = cmd.config_widget()
        line_edits = widget.findChildren(QLineEdit)
        assert line_edits, "Config widget should have a QLineEdit"
        line_edits[0].setText("'new/path.txt'")
        line_edits[0].editingFinished.emit()
        assert cmd.path_expr == "'new/path.txt'"

    def test_config_widget_refreshes_when_trace_catalog_changes(self, qapp, engine):
        from qtpy.QtWidgets import QCheckBox

        from stoner_measurement.plugins.state_scan import CounterPlugin

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        widget = cmd.config_widget()
        assert not any(check.text() == "counter.data" for check in widget.findChildren(QCheckBox))

        counter = CounterPlugin()
        counter.collect_data = True
        engine.update_step_plugin_catalog([counter])

        assert any(check.text() == "counter.data" for check in widget.findChildren(QCheckBox))

    def test_config_widget_preserves_unchecked_trace_when_source_is_renamed(
        self, qapp, engine, managed_qt_widget
    ):
        from qtpy.QtWidgets import QCheckBox

        from stoner_measurement.plugins.trace import DummyPlugin

        source = DummyPlugin()
        cmd = SaveCommand()
        engine.add_plugin("dummy", source)
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([source, cmd])
        cmd.trace_selection = {"dummy:Dummy": False}
        widget = managed_qt_widget(cmd.config_widget())

        source.instance_name = "renamed"
        engine.rename_plugin("dummy", "renamed")

        renamed_check = next(
            check
            for check in widget.findChildren(QCheckBox)
            if check.text() == "renamed:Dummy"
        )
        assert renamed_check.isChecked() is False
        assert cmd.trace_selection == {"renamed:Dummy": False}

    def test_config_widget_warns_when_the_last_trace_is_deselected(
        self, engine, managed_plugin_config_tabs, monkeypatch
    ):
        from qtpy.QtWidgets import QCheckBox, QMessageBox

        from stoner_measurement.plugins.trace import DummyPlugin

        first = DummyPlugin()
        second = DummyPlugin()
        second.instance_name = "second"
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([first, second, cmd])
        warnings = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
        widget = dict(managed_plugin_config_tabs(cmd))["General"]
        checkboxes = {check.text(): check for check in widget.findChildren(QCheckBox)}

        checkboxes["dummy:Dummy"].click()
        assert warnings == []
        checkboxes["second:Dummy"].click()
        assert warnings == [("No traces selected", "Select at least one trace to save.")]
        assert cmd.trace_selection == {"dummy:Dummy": False, "second:Dummy": False}
        checkboxes["dummy:Dummy"].click()
        assert len(warnings) == 1
        cmd.configure()

    def test_execute_writes_tdi_file(self, qapp, engine, tmp_path):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()
        assert out_file.exists()
        first_line = out_file.read_text().splitlines()[0]
        assert first_line.startswith("TDI Format 2.0")

    def test_execute_tdi_tab_delimited(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        lines = out_file.read_text().splitlines()
        # All rows must be tab-separated with the same number of columns.
        assert all("\t" in line for line in lines if line)

    def test_execute_tdi_column_headers(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        header = out_file.read_text().splitlines()[0].split("\t")
        # First cell is "TDI Format 2.0"; remaining cells are channel headers.
        assert header[0] == "TDI Format 2.0"
        # Headers use the canonical "{instance}:{trace}:{column} ({units})" format.
        assert "dummy:Dummy:I (A)" in header[1:]
        assert "dummy:Dummy:V (V)" in header[1:]

    def test_execute_tdi_metadata_in_column_zero(self, qapp, engine, tmp_path):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([cmd])
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        lines = out_file.read_text().splitlines()
        # Rows after the header must have metadata entries in column 0.
        meta_cells = [line.split("\t")[0] for line in lines[1:] if line]
        assert any("{" in cell and "}" in cell and "=" in cell for cell in meta_cells)

    def test_execute_tdi_plugin_state_flattened(self, qapp, engine, tmp_path):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([cmd])
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        text = out_file.read_text()
        # Sequence order is a compact list of instance names; configuration is
        # directly addressable by that unique instance name at the root.
        assert "sequence[0]{str}='save'" in text
        assert "save.instance_name{str}='save'" in text

    def test_execute_tdi_step_plugin_state_flattened(self, qapp, engine, tmp_path):
        """Only step plugins that are part of the sequence appear in metadata."""
        from stoner_measurement.plugins.trace import DummyPlugin

        in_sequence = DummyPlugin()
        in_sequence.instance_name = "step_in_seq"
        not_in_sequence = DummyPlugin()
        not_in_sequence.instance_name = "step_not_in_seq"
        engine.add_plugin("available_but_unused", not_in_sequence)
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([in_sequence, cmd])
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        text = out_file.read_text()
        # Only instances in the linear sequence list are included; registered
        # plugin types that are merely available in memory are excluded.
        assert "sequence[0]{str}='step_in_seq'" in text
        assert "sequence[1]{str}='save'" in text
        assert "step_in_seq.instance_name{str}='step_in_seq'" in text
        assert "save.instance_name{str}='save'" in text
        assert "step_not_in_seq" not in text

    def test_execute_tdi_nested_step_paths_are_dotted(self, qapp, engine, tmp_path):
        """Nested UI steps retain their hierarchy in the flat metadata list."""
        from stoner_measurement.core.sequence_metadata import sequence_json_from_data_file
        from stoner_measurement.core.serializer import sequence_from_json
        from stoner_measurement.plugins.state_control import CounterPlugin
        from stoner_measurement.plugins.trace import DummyPlugin

        outer = CounterPlugin()
        outer.instance_name = "outer"
        inner = CounterPlugin()
        inner.instance_name = "inner"
        leaf = DummyPlugin()
        leaf.instance_name = "leaf"
        sibling = DummyPlugin()
        sibling.instance_name = "sibling"
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([outer, inner, leaf, sibling])
        engine._namespace["sequence"] = SimpleNamespace(  # noqa: SLF001
            steps=[(outer, [(inner, [leaf])]), sibling]
        )
        out_file = tmp_path / "nested.txt"
        cmd.path_expr = repr(str(out_file))

        cmd.execute()

        text = out_file.read_text()
        assert "sequence[0]{str}='outer'" in text
        assert "sequence[1]{str}='outer.inner'" in text
        assert "sequence[2]{str}='outer.inner.leaf'" in text
        assert "sequence[3]{str}='sibling'" in text

        restored = sequence_from_json(sequence_json_from_data_file(out_file))
        restored_outer, outer_children = restored[0]
        restored_inner, inner_children = outer_children[0]
        assert restored_outer.instance_name == "outer"
        assert restored_inner.instance_name == "inner"
        assert inner_children[0].instance_name == "leaf"
        assert restored[1].instance_name == "sibling"

    def test_execute_tdi_values_in_metadata(self, qapp, engine, tmp_path):
        import numpy as np
        import pandas as pd

        from stoner_measurement.core.sequence_metadata import metadata_from_flattened

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        # Populate the outputs after add_plugin rebuilds the value catalogue.
        engine._namespace.update(
            matrix=np.array([[1.25, np.nan], [np.inf, -np.inf]]),
            single=np.array([3.0]),
            empty=np.empty((2, 0)),
            missing=pd.NA,
            _values={
                "test:reading": "42.0",
                "matrix": "matrix",
                "single": "single",
                "empty": "empty",
                "missing": "missing",
            },
        )
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        text = out_file.read_text(encoding="utf-8")
        assert "outputs.test:reading{float}=42.0" in text
        metadata = metadata_from_flattened(line.split("\t", 1)[0] for line in text.splitlines()[1:])
        np.testing.assert_equal(metadata["outputs"]["matrix"], [[1.25, np.nan], [np.inf, -np.inf]])
        assert metadata["outputs"]["single"] == 3.0
        assert metadata["outputs"]["empty"] == [[], []]
        assert metadata["outputs"]["missing"] is pd.NA

    def test_execute_tdi_numerical_data_rows(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        result = plugin.measure({})
        n_points = len(result["Dummy"].x)

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        lines = out_file.read_text().splitlines()
        data_rows = lines[1:]  # skip header
        # There must be at least as many rows as data points.
        assert len(data_rows) >= n_points

    def test_trace_mode_includes_every_dataframe_column(self, qapp, engine):
        """Multicolumn traces must not be reduced to the legacy primary y view."""
        import pandas as pd

        from stoner_measurement.core import TraceData

        frame = pd.DataFrame(
            {
                "x": [0.1, 0.2],
                "voltage": [1.0, 2.0],
                "resistance": [10.0, 20.0],
            }
        )
        trace = TraceData(
            frame,
            names={"x": "Current", "voltage": "Voltage", "resistance": "Resistance"},
            units={"x": "A", "voltage": "V", "resistance": "Ω"},
        )
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine._namespace["trace"] = trace
        engine._namespace["_traces"] = {"source:IV": "trace"}

        columns = cmd._build_trace_columns(ns=engine._namespace, trace_keys=None)

        assert [name for name, _values in columns] == [
            "source:IV:Current (A)",
            "source:IV:Voltage (V)",
            "source:IV:Resistance (Ω)",
        ]

    @pytest.mark.parametrize("incremental", [False, True])
    def test_tdi_keeps_columns_with_nonnumeric_cells(self, qapp, engine, tmp_path, incremental):
        import numpy as np
        import pandas as pd

        from stoner_measurement.core import TraceData

        trace = TraceData(
            pd.DataFrame(
                {"x": [0, 1, 2], "voltage": ["1.25", "invalid", pd.NA], "resistance": [10, 20, 30]}
            )
        )
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine._namespace.update(trace=trace, _traces={"source:IV": "trace"})
        cmd.incremental_save = incremental
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        table = pd.read_csv(out_file, sep="\t", nrows=3)
        assert list(table.columns[1:]) == [
            "source:IV:x ()",
            "source:IV:voltage ()",
            "source:IV:resistance ()",
        ]
        np.testing.assert_equal(table.iloc[:, 2].to_numpy(), [1.25, np.nan, np.nan])
        np.testing.assert_equal(table.iloc[:, 3].to_numpy(), [10, 20, 30])

    def test_execute_creates_parent_dirs(self, qapp, engine, tmp_path):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "subdir" / "nested" / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()
        assert out_file.exists()

    def test_execute_raises_when_detached(self, qapp):
        cmd = SaveCommand()
        with pytest.raises(RuntimeError):
            cmd.execute()

    def test_execute_raises_for_non_string_path(self, qapp, engine):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.path_expr = "42"  # evaluates to int, not str
        with pytest.raises(TypeError):
            cmd.execute()

    def test_generate_action_code(self, qapp):
        cmd = SaveCommand()
        lines = cmd.generate_action_code(1, [], lambda s, i: [])
        assert lines[0] == "    save()"

    # ------------------------------------------------------------------
    # New attributes and serialisation
    # ------------------------------------------------------------------

    def test_default_trace_selection_empty(self, qapp):
        assert SaveCommand().trace_selection == {}

    def test_default_no_overwrite_true(self, qapp):
        assert SaveCommand().no_overwrite is True

    def test_default_incremental_save_false(self, qapp):
        assert SaveCommand().incremental_save is False

    def test_default_save_format_tdi(self, qapp):
        assert SaveCommand().save_format == "tdi"

    def test_to_json_includes_new_fields(self, qapp):
        cmd = SaveCommand()
        cmd.no_overwrite = False
        cmd.incremental_save = True
        cmd.save_format = "nexus"
        d = cmd.to_json()
        assert "save_mode" not in d
        assert "data_source" not in d
        assert d["no_overwrite"] is False
        assert d["incremental_save"] is True
        assert d["save_format"] == "nexus"
        assert "trace_selection" in d

    def test_restore_from_json_new_fields(self, qapp):
        from stoner_measurement.plugins.base_plugin import BasePlugin

        cmd = SaveCommand()
        cmd.no_overwrite = False
        cmd.incremental_save = True
        cmd.save_format = "nexus"
        cmd.trace_selection = {"dummy:Dummy": False}
        restored = BasePlugin.from_json(cmd.to_json())
        assert isinstance(restored, SaveCommand)
        assert restored.no_overwrite is False
        assert restored.incremental_save is True
        assert restored.save_format == "nexus"
        assert restored.trace_selection == {"dummy:Dummy": False}

    def test_registered_save_writers_include_tdi_and_nexus(self, qapp):
        from stoner_measurement.plugins.command.save import SAVE_WRITERS

        assert set(SAVE_WRITERS) >= {"tdi", "nexus"}

    # ------------------------------------------------------------------
    # No-overwrite behaviour
    # ------------------------------------------------------------------

    def test_no_overwrite_increments_filename(self, qapp, engine, tmp_path):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.no_overwrite = True

        # First write: file created at original path.
        cmd.execute()
        assert out_file.exists()

        # Second write: should create out_001.txt instead of overwriting.
        cmd.execute()
        versioned = tmp_path / "out_001.txt"
        assert versioned.exists()

    def test_no_overwrite_false_overwrites(self, qapp, engine, tmp_path):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.no_overwrite = False

        # Write an initial sentinel string to the file.
        out_file.write_text("sentinel content\n", encoding="utf-8")

        # Execute should overwrite with TDI content.
        cmd.execute()
        text = out_file.read_text(encoding="utf-8")
        assert "TDI Format 2.0" in text
        assert "sentinel" not in text

    def test_execute_nexus_without_h5py_raises_clear_error(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.command.save import NexusSaveWriter

        if NexusSaveWriter.available():
            pytest.skip("h5py is installed; missing dependency path is not active")

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.save_format = "nexus"
        cmd.path_expr = repr(str(tmp_path / "out.nxs"))

        with pytest.raises(RuntimeError, match="h5py"):
            cmd.execute()

    def test_execute_nexus_writes_nexus_layout_with_h5py(self, qapp, engine, tmp_path, monkeypatch):
        import sys
        import types

        written_roots = []
        files = {}

        class _FakeDataset:
            def __init__(self, data, **kwargs):
                self.data = list(data)
                self.attrs = {}
                self.kwargs = kwargs

            @property
            def shape(self):
                return (len(self.data),)

            def resize(self, shape):
                new_size = shape[0]
                if new_size < len(self.data):
                    self.data = self.data[:new_size]
                else:
                    self.data.extend([0.0] * (new_size - len(self.data)))

            def __setitem__(self, key, values):
                if isinstance(key, slice):
                    start = key.start or 0
                    for offset, value in enumerate(values):
                        self.data[start + offset] = value
                else:
                    self.data[key] = values

        class _FakeGroup:
            def __init__(self):
                self.attrs = {}
                self.groups = {}
                self.datasets = {}

            def __getitem__(self, key):
                if key in self.groups:
                    return self.groups[key]
                return self.datasets[key]

            def create_group(self, name):
                group = _FakeGroup()
                self.groups[name] = group
                return group

            def create_dataset(self, name, data, **kwargs):
                dataset = _FakeDataset(data, **kwargs)
                self.datasets[name] = dataset
                return dataset

        class _FakeFile(_FakeGroup):
            def __init__(self, path, mode):
                root = files.get(path)
                if mode == "w" or root is None:
                    root = _FakeGroup()
                    files[path] = root
                self.__dict__ = root.__dict__
                self.path = path
                self.mode = mode

            def __enter__(self):
                written_roots.append(self)
                return self

            def __exit__(self, *_exc_info):
                return False

        fake_h5py = types.SimpleNamespace(
            File=_FakeFile,
            string_dtype=lambda *, encoding: str,
        )
        monkeypatch.setitem(sys.modules, "h5py", fake_h5py)

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.save_format = "nexus"
        cmd.path_expr = repr(str(tmp_path / "out.nxs"))

        cmd.execute()

        root = written_roots[0]
        entry = root.groups["entry"]
        data = entry.groups["data"]
        metadata = entry.groups["metadata"]
        assert root.attrs["file_format"] == "NeXus"
        assert entry.attrs["NX_class"] == "NXentry"
        assert data.attrs["NX_class"] == "NXdata"
        assert metadata.attrs["NX_class"] == "NXcollection"
        assert "flattened" in metadata.datasets
        assert all(dataset.kwargs["maxshape"] == (None,) for dataset in data.datasets.values())
        assert all(dataset.kwargs["chunks"] is True for dataset in data.datasets.values())

    def test_incremental_nexus_appends_resizable_datasets(
        self, qapp, engine, tmp_path, monkeypatch
    ):
        import sys
        import types

        from stoner_measurement.plugins.state_control import CounterPlugin

        files = {}

        class _FakeDataset:
            def __init__(self, data, **kwargs):
                self.data = list(data)
                self.attrs = {}
                self.kwargs = kwargs
                self.resize_calls = []

            @property
            def shape(self):
                return (len(self.data),)

            def resize(self, shape):
                self.resize_calls.append(shape)
                new_size = shape[0]
                self.data.extend([0.0] * (new_size - len(self.data)))

            def __setitem__(self, key, values):
                start = key.start or 0
                for offset, value in enumerate(values):
                    self.data[start + offset] = float(value)

        class _FakeGroup:
            def __init__(self):
                self.attrs = {}
                self.groups = {}
                self.datasets = {}

            def __getitem__(self, key):
                if key in self.groups:
                    return self.groups[key]
                return self.datasets[key]

            def create_group(self, name):
                group = _FakeGroup()
                self.groups[name] = group
                return group

            def create_dataset(self, name, data, **kwargs):
                dataset = _FakeDataset(data, **kwargs)
                self.datasets[name] = dataset
                return dataset

        class _FakeFile(_FakeGroup):
            def __init__(self, path, mode):
                root = files.get(path)
                if mode == "w" or root is None:
                    root = _FakeGroup()
                    files[path] = root
                self.__dict__ = root.__dict__

            def __enter__(self):
                return self

            def __exit__(self, *_exc_info):
                return False

        fake_h5py = types.SimpleNamespace(
            File=_FakeFile,
            string_dtype=lambda *, encoding: str,
        )
        monkeypatch.setitem(sys.modules, "h5py", fake_h5py)

        counter = CounterPlugin()
        counter.collect_data = True
        engine.add_plugin("counter", counter)
        engine.update_step_plugin_catalog([counter])
        _set_collected_state_data(counter, [1.0, 2.0])

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.save_format = "nexus"
        cmd.incremental_save = True
        out_file = tmp_path / "out.nxs"
        cmd.path_expr = repr(str(out_file))

        cmd.execute()
        _set_collected_state_data(counter, [1.0, 2.0, 3.0, 4.0])
        cmd.execute()

        root = files[out_file]
        data = root.groups["entry"].groups["data"]
        assert data.datasets["counter_data_value"].data == [1.0, 2.0, 3.0, 4.0]
        assert data.datasets["counter_data_signal"].data == [1.0, 2.0, 3.0, 4.0]
        assert data.datasets["counter_data_value"].resize_calls == [(4,)]
        assert data.datasets["counter_data_signal"].resize_calls == [(4,)]

    # ------------------------------------------------------------------
    # Trace selection
    # ------------------------------------------------------------------

    def test_configure_rejects_an_empty_trace_catalogue(self, engine):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)

        with pytest.raises(ValidationError, match="Select at least one trace to save"):
            cmd.configure()

    def test_configure_rejects_disabled_traces_even_with_a_stale_selection(self, engine):
        from stoner_measurement.plugins.trace import DummyPlugin

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([DummyPlugin(), cmd])
        cmd.trace_selection = {"dummy:Dummy": False, "removed:Dummy": True}

        with pytest.raises(ValidationError, match="Select at least one trace to save"):
            cmd.configure()

    def test_configure_accepts_a_default_selection_before_acquisition(self, engine):
        from stoner_measurement.plugins.trace import DummyPlugin

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([DummyPlugin(), cmd])

        cmd.configure()

    def test_trace_selection_excludes_disabled_trace(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        # Disable the 'dummy:Dummy' trace.
        cmd.trace_selection = {"dummy:Dummy": False}
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        header = out_file.read_text().splitlines()[0].split("\t")
        # No trace columns should be present.
        assert header == ["TDI Format 2.0"]

    def test_trace_selection_all_enabled_by_default(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        cmd.trace_selection = {}  # empty dict → all enabled
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        header = out_file.read_text().splitlines()[0].split("\t")
        assert any("Dummy:" in h for h in header[1:])

    # ------------------------------------------------------------------
    # Trace column header format
    # ------------------------------------------------------------------

    def test_trace_column_header_uses_canonical_instance_trace_column_name(
        self, qapp, engine, tmp_path
    ):
        """Column headers include the unique instance, trace, and column names."""
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute()

        header = out_file.read_text().splitlines()[0].split("\t")
        assert "dummy:Dummy:I (A)" in header[1:]
        assert "dummy:Dummy:V (V)" in header[1:]

    # ------------------------------------------------------------------
    # Collected state traces
    # ------------------------------------------------------------------

    def test_execute_saves_collected_state_trace(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.state_control import CounterPlugin

        counter = CounterPlugin()
        counter.collect_data = True
        engine.add_plugin("counter", counter)
        engine.update_step_plugin_catalog([counter])
        _set_collected_state_data(counter, [1.0, 2.0])

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd.execute(trace="counter.data")

        lines = out_file.read_text().splitlines()
        header = lines[0].split("\t")
        assert any("counter.data:Value" in item for item in header)
        assert any("counter.data:Signal" in item for item in header)
        assert lines[1].split("\t")[1] == "1.0"
        assert lines[2].split("\t")[1] == "2.0"

    def test_incremental_state_trace_appends_only_new_rows(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.state_control import CounterPlugin

        counter = CounterPlugin()
        counter.collect_data = True
        engine.add_plugin("counter", counter)
        engine.update_step_plugin_catalog([counter])
        _set_collected_state_data(counter, [float(i) for i in range(40)])

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.trace_selection = {"counter.data": True}
        cmd.incremental_save = True
        cmd.no_overwrite = False
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))

        cmd.execute()
        first_lines = out_file.read_text(encoding="utf-8").splitlines()
        _set_collected_state_data(counter, [float(i) for i in range(43)])
        cmd.execute()

        second_lines = out_file.read_text(encoding="utf-8").splitlines()
        assert second_lines[: len(first_lines)] == first_lines
        assert len(second_lines) == len(first_lines) + 3
        assert [line.split("\t")[1] for line in second_lines[-3:]] == ["40.0", "41.0", "42.0"]

    @pytest.mark.parametrize("initial_rows", [2, 40])
    def test_incremental_tdi_backfills_new_columns(self, qapp, engine, tmp_path, initial_rows):
        import pandas as pd

        from stoner_measurement.core import TraceData
        from stoner_measurement.plugins.trace import DummyPlugin

        dummy = DummyPlugin()
        cmd = SaveCommand()
        engine.add_plugin("dummy", dummy)
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([dummy, cmd])
        cmd.incremental_save = True
        path = tmp_path / "growing.txt"
        cmd.path_expr = repr(str(path))

        def save(columns):
            trace = TraceData(pd.DataFrame(columns), names={"x": "Time\tstep"})
            dummy.data = {"Dummy": trace}
            cmd.execute()
            return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]

        initial_header, *initial_data = save({"x": range(initial_rows), "y": [10] * initial_rows})
        assert initial_header == [
            "TDI Format 2.0",
            r"dummy:Dummy:Time\tstep ()",
            "dummy:Dummy:y ()",
        ]

        # A new column arrives before both old columns, and the live trace has replaced old values.
        next_rows = initial_rows + 1
        header, *data = save(
            {"new": [30] * next_rows, "y": [20] * next_rows, "x": [99] * next_rows}
        )
        assert header == [*initial_header, "dummy:Dummy:new ()"]
        assert all(len(row) == len(header) for row in data)
        assert [row[:3] for row in data[:initial_rows]] == initial_data[:initial_rows]
        assert all(isnan(float(row[3])) for row in data[:initial_rows])
        assert data[initial_rows][1:] == ["99.0", "20.0", "30.0"]
        assert [row[0] for row in data[: len(initial_data)]] == [row[0] for row in initial_data]
        assert all(row[1:] == ["", "", ""] for row in data[next_rows:])

        # An absent column leaves a NaN on the next row without shifting the other readings.
        final_header, *final_data = save(
            {"new": [40] * (next_rows + 1), "x": [100] * (next_rows + 1)}
        )
        assert final_header == header
        assert final_data[:next_rows] == data[:next_rows]
        assert all(len(row) == len(header) for row in final_data)
        assert final_data[next_rows][1] == "100.0"
        assert isnan(float(final_data[next_rows][2]))
        assert final_data[next_rows][3] == "40.0"

    @pytest.mark.parametrize("save_format", ["tdi", "nexus"])
    @pytest.mark.parametrize("starts_empty", [False, True])
    def test_incremental_mixed_traces_keep_each_saved_reading(
        self, qapp, engine, tmp_path, save_format, starts_empty
    ):
        from stoner_measurement.core import TraceData
        from stoner_measurement.plugins.state_scan import CounterPlugin
        from stoner_measurement.plugins.trace import DummyPlugin

        if save_format == "nexus":
            h5py = pytest.importorskip("h5py")

        dummy = DummyPlugin()
        counter = CounterPlugin()
        counter.collect_data = True
        counter.collect_outputs = []
        cmd = SaveCommand()
        engine.add_plugin("dummy", dummy)
        engine.add_plugin("counter", counter)
        engine.add_plugin("save", cmd)
        engine.update_step_plugin_catalog([dummy, counter, cmd])
        cmd.save_format = save_format
        cmd.incremental_save = True
        path = tmp_path / ("mixed.txt" if save_format == "tdi" else "mixed.nxs")
        cmd.path_expr = repr(str(path))

        def collect(value):
            counter.meas_flag = True
            counter.value = value
            counter.collect()

        if not starts_empty:
            collect(1.0)
        dummy.data = {"Dummy": TraceData.from_xy([0.0], [10.0])}
        cmd()

        if starts_empty:
            collect(1.0)
        collect(2.0)
        dummy.data = {"Dummy": TraceData.from_xy([0.0], [20.0])}
        cmd()

        # Replacing a short trace without adding a row must leave saved readings intact.
        before = path.read_bytes()
        dummy.data = {"Dummy": TraceData.from_xy([0.0], [99.0])}
        cmd()
        assert path.read_bytes() == before

        # A shorter multi-row trace uses the same rule as a single-row trace.
        collect(3.0)
        collect(4.0)
        dummy.data = {"Dummy": TraceData.from_xy([0.0, 1.0], [25.0, 30.0])}
        cmd()

        signal_header = "dummy:Dummy:y ()"
        state_header = "counter.data:Value ()"
        iteration_header = "counter.data:Iteration ()"
        if save_format == "tdi":
            header, *rows = [
                line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()
            ]
            assert iteration_header in header
            signal_index = header.index(signal_header)
            state_index = header.index(state_header)
            saved = [
                (float(row[state_index]), float(row[signal_index])) for row in rows if row[state_index]
            ]
        else:
            with h5py.File(path) as handle:
                columns = {ds.attrs["original_name"]: ds[:] for ds in handle["entry/data"].values()}
            assert iteration_header in columns
            saved = list(zip(columns[state_header], columns[signal_header], strict=True))
        first_state, first_signal = saved[0]
        assert first_signal == 10.0
        assert isnan(first_state) if starts_empty else first_state == 1.0
        assert saved[1:] == [(2.0, 20.0), (3.0, 30.0), (4.0, 30.0)]

    def test_incremental_state_trace_reuses_no_overwrite_filename(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.state_control import CounterPlugin

        counter = CounterPlugin()
        counter.collect_data = True
        engine.add_plugin("counter", counter)
        engine.update_step_plugin_catalog([counter])
        _set_collected_state_data(counter, [float(i) for i in range(40)])

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.incremental_save = True
        cmd.no_overwrite = True
        out_file = tmp_path / "out.txt"
        out_file.write_text("sentinel\n", encoding="utf-8")
        cmd.path_expr = repr(str(out_file))

        cmd.execute()
        _set_collected_state_data(counter, [float(i) for i in range(41)])
        cmd.execute()

        versioned = tmp_path / "out_001.txt"
        assert out_file.read_text(encoding="utf-8") == "sentinel\n"
        assert versioned.exists()
        assert not (tmp_path / "out_002.txt").exists()
        assert versioned.read_text(encoding="utf-8").splitlines()[-1].split("\t")[1] == "40.0"

    def test_incremental_no_overwrite_selects_new_file_after_reconnect(
        self, qapp, engine, tmp_path
    ):
        from stoner_measurement.plugins.state_control import CounterPlugin

        counter = CounterPlugin()
        counter.collect_data = True
        engine.add_plugin("counter", counter)
        engine.update_step_plugin_catalog([counter])
        _set_collected_state_data(counter, [0.0, 1.0])

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.trace_selection = {"counter.data": True}
        cmd.incremental_save = True
        cmd.no_overwrite = True
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))

        cmd.connect()
        cmd.execute()
        _set_collected_state_data(counter, [0.0, 1.0, 2.0])
        cmd.execute()

        cmd.connect()
        cmd.execute()

        assert out_file.exists()
        assert (tmp_path / "out_001.txt").exists()
        assert not (tmp_path / "out_002.txt").exists()

        def saved_values(path):
            return [
                cells[1]
                for line in path.read_text(encoding="utf-8").splitlines()[1:]
                if len(cells := line.split("\t")) > 1 and cells[1]
            ]

        assert saved_values(out_file) == ["0.0", "1.0", "2.0"]
        assert saved_values(tmp_path / "out_001.txt") == ["0.0", "1.0", "2.0"]

    def test_generated_sequence_connects_save_before_repeated_calls(self, qapp, engine):
        cmd = SaveCommand()
        code = engine.generate_sequence_code([cmd, cmd], {"save": cmd})
        assert code.count("save.connect()") == 1
        assert code.count("save()") == 2
        assert code.index("save.connect()") < code.index("save()")

    # ------------------------------------------------------------------
    # Config widget — new controls
    # ------------------------------------------------------------------

    def test_config_widget_has_no_overwrite_checkbox(self, qapp):
        from qtpy.QtWidgets import QCheckBox

        cmd = SaveCommand()
        widget = cmd.config_widget()
        checkboxes = widget.findChildren(QCheckBox)
        assert len(checkboxes) >= 1

    def test_config_widget_has_mode_combobox(self, qapp):
        from qtpy.QtWidgets import QComboBox

        cmd = SaveCommand()
        widget = cmd.config_widget()
        combos = widget.findChildren(QComboBox)
        # At least one combobox for mode selection.
        assert len(combos) >= 1

    def test_config_widget_has_browse_button(self, qapp):
        from qtpy.QtWidgets import QPushButton

        cmd = SaveCommand()
        widget = cmd.config_widget()
        buttons = widget.findChildren(QPushButton)
        assert any("Browse" in btn.text() for btn in buttons)

    def test_apply_path_wraps_unquoted_string(self, qapp):
        """Typing a plain path without quotes should auto-add single quotes."""
        from qtpy.QtWidgets import QLineEdit

        cmd = SaveCommand()
        widget = cmd.config_widget()
        line_edits = widget.findChildren(QLineEdit)
        assert line_edits, "Config widget should have a QLineEdit"
        line_edits[0].setText("data/plain_path.txt")
        line_edits[0].editingFinished.emit()
        assert cmd.path_expr == repr("data/plain_path.txt")

    def test_apply_path_leaves_quoted_string_unchanged(self, qapp):
        """Text already starting with a quote should not be double-quoted."""
        from qtpy.QtWidgets import QLineEdit

        cmd = SaveCommand()
        widget = cmd.config_widget()
        line_edits = widget.findChildren(QLineEdit)
        line_edits[0].setText("'data/output.txt'")
        line_edits[0].editingFinished.emit()
        assert cmd.path_expr == "'data/output.txt'"

    def test_apply_path_leaves_fstring_unchanged(self, qapp):
        """An f-string expression should not be modified."""
        from qtpy.QtWidgets import QLineEdit

        cmd = SaveCommand()
        widget = cmd.config_widget()
        line_edits = widget.findChildren(QLineEdit)
        line_edits[0].setText("f'data/run_{index}.txt'")
        line_edits[0].editingFinished.emit()
        assert cmd.path_expr == "f'data/run_{index}.txt'"

    # ------------------------------------------------------------------
    # execute — default data directory resolution
    # ------------------------------------------------------------------

    def test_execute_resolves_relative_path_against_data_directory(self, qapp, engine, tmp_path):
        """Relative path_expr should be resolved against the configured default data directory."""
        from unittest.mock import patch

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.path_expr = "'subdir/out.txt'"

        with patch(
            "stoner_measurement.app_config.default_data_directory", return_value=str(tmp_path)
        ):
            cmd.execute()

        expected = tmp_path / "subdir" / "out.txt"
        assert expected.exists()

    def test_execute_interpolates_placeholders_after_joining_preference_path(
        self, qapp, engine, tmp_path
    ):
        """Replacement fields in the preference-sourced root use the engine namespace."""
        from unittest.mock import patch

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine._namespace["project"] = "alpha"  # noqa: SLF001
        cmd.path_expr = "'out.txt'"
        configured_root = tmp_path / "project_{project}"

        with patch(
            "stoner_measurement.app_config.default_data_directory",
            return_value=str(configured_root),
        ):
            cmd.execute()

        assert (tmp_path / "project_alpha" / "out.txt").exists()

    def test_execute_joins_existing_fstring_before_evaluating_full_path(
        self, qapp, engine, tmp_path
    ):
        """Both root and explicit filename f-string fields interpolate in one full path."""
        from unittest.mock import patch

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine._namespace.update(project="alpha", run_index=7)  # noqa: SLF001
        cmd.path_expr = "f'run_{run_index:03d}.txt'"
        configured_root = tmp_path / "project_{project}"

        with patch(
            "stoner_measurement.app_config.default_data_directory",
            return_value=str(configured_root),
        ):
            cmd.execute()

        assert (tmp_path / "project_alpha" / "run_007.txt").exists()

    def test_execute_absolute_path_ignores_data_directory(self, qapp, engine, tmp_path):
        """An absolute path_expr must not be prefixed with the data directory."""
        from unittest.mock import patch

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "absolute_out.txt"
        cmd.path_expr = repr(str(out_file))

        with patch(
            "stoner_measurement.app_config.default_data_directory", return_value="/some/other/dir"
        ):
            cmd.execute()

        assert out_file.exists()

    def test_execute_automatically_promotes_path_template_to_fstring(self, qapp, engine, tmp_path):
        """A quoted filename containing a replacement field should interpolate automatically."""
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine._namespace["run_index"] = 7  # noqa: SLF001
        template = str(tmp_path / "run_{run_index:03d}.txt")
        cmd.path_expr = repr(template)

        cmd.execute()

        assert (tmp_path / "run_007.txt").exists()
        assert cmd.path_expr == repr(template)

    def test_execute_automatically_promotes_raw_path_template(self, qapp, engine, tmp_path):
        """A raw Windows-style path should become an ``fr`` string at evaluation time."""
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine._namespace["run_index"] = 8  # noqa: SLF001
        template = str(tmp_path / "run_{run_index:03d}.txt")
        cmd.path_expr = f"r'{template}'"

        cmd.execute()

        assert (tmp_path / "run_008.txt").exists()
        assert cmd.path_expr == f"r'{template}'"

    @pytest.mark.parametrize("prefix", ["f", "fr", "rf", "F", "FR", "RF"])
    def test_execute_leaves_existing_fstring_prefix_unchanged(self, qapp, engine, tmp_path, prefix):
        """Existing f-string prefixes should not receive a second ``f``."""
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        engine._namespace["run_index"] = 9  # noqa: SLF001
        template = str(tmp_path / "run_{run_index:03d}.txt")
        literal = f"'{template}'" if "r" in prefix.lower() else repr(template)
        cmd.path_expr = f"{prefix}{literal}"

        cmd.execute()

        assert (tmp_path / "run_009.txt").exists()
        assert cmd.path_expr == f"{prefix}{literal}"

    # ------------------------------------------------------------------
    # execute / __call__ keyword parameter overrides
    # ------------------------------------------------------------------

    def test_execute_trace_kwarg_filters_to_single_trace(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))

        # Pass the trace key explicitly; trace_selection is irrelevant.
        cmd.execute(trace="dummy:Dummy")
        header = out_file.read_text().splitlines()[0].split("\t")
        assert any("Dummy:" in h for h in header[1:])

    def test_execute_trace_kwarg_as_list(self, qapp, engine, tmp_path):
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))

        # List with a single valid trace key.
        cmd.execute(trace=["dummy:Dummy"])
        header = out_file.read_text().splitlines()[0].split("\t")
        assert any("Dummy:" in h for h in header[1:])

    def test_execute_trace_kwarg_excludes_unspecified_traces(self, qapp, engine, tmp_path):
        """When trace kwarg is given, only the listed traces should appear."""
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))

        # Pass an empty list — no traces should be saved.
        cmd.execute(trace=[])
        header = out_file.read_text().splitlines()[0].split("\t")
        assert header == ["TDI Format 2.0"]

    def test_execute_trace_kwarg_overrides_trace_selection(self, qapp, engine, tmp_path):
        """trace kwarg should override trace_selection config."""
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        # Config says: save NO traces.
        cmd.trace_selection = {"dummy:Dummy": False}
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))

        # But kwarg overrides the config and explicitly asks for dummy:Dummy.
        cmd.execute(trace="dummy:Dummy")
        header = out_file.read_text().splitlines()[0].split("\t")
        assert any("Dummy:" in h for h in header[1:])

    def test_execute_no_overwrite_kwarg_overrides_config(self, qapp, engine, tmp_path):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "out.txt"
        # Configured to overwrite.
        cmd.no_overwrite = False
        cmd.path_expr = repr(str(out_file))

        # Write sentinel content, then call with no_overwrite=True.
        out_file.write_text("sentinel\n", encoding="utf-8")
        cmd.execute(no_overwrite=True)

        # Original file should be intact; a versioned file should exist.
        assert out_file.read_text(encoding="utf-8") == "sentinel\n"
        versioned = tmp_path / "out_001.txt"
        assert versioned.exists()

    def test_execute_no_overwrite_false_kwarg_overrides_config(self, qapp, engine, tmp_path):
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        out_file = tmp_path / "out.txt"
        # Configured to never overwrite.
        cmd.no_overwrite = True
        cmd.path_expr = repr(str(out_file))

        # Write sentinel, then call with no_overwrite=False → should overwrite.
        out_file.write_text("sentinel\n", encoding="utf-8")
        cmd.execute(no_overwrite=False)
        text = out_file.read_text(encoding="utf-8")
        assert "TDI Format 2.0" in text

    def test_call_trace_kwarg_forwarded(self, qapp, engine, tmp_path):
        """__call__ should forward kwargs to execute."""
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))

        cmd(trace="dummy:Dummy")
        header = out_file.read_text().splitlines()[0].split("\t")
        assert any("Dummy:" in h for h in header[1:])

    def test_call_no_args_uses_config(self, qapp, engine, tmp_path):
        """__call__() with no args should behave identically to execute()."""
        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))
        cmd()
        assert out_file.exists()
        assert out_file.read_text(encoding="utf-8").startswith("TDI Format 2.0")

    def test_execute_trace_kwarg_does_not_mutate_trace_selection(self, qapp, engine, tmp_path):
        """Passing the trace kwarg must not modify self.trace_selection."""
        from stoner_measurement.plugins.trace import DummyPlugin
        from stoner_measurement.scan import SteppedScanGenerator

        plugin = DummyPlugin()
        plugin.scan_generator = SteppedScanGenerator(
            start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
        )
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugin.measure({})

        cmd = SaveCommand()
        engine.add_plugin("save", cmd)
        cmd.no_overwrite = False
        original_selection = {}
        cmd.trace_selection = original_selection
        out_file = tmp_path / "out.txt"
        cmd.path_expr = repr(str(out_file))

        cmd.execute(trace="dummy:Dummy")
        assert cmd.trace_selection is original_selection
        assert cmd.trace_selection == {}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
