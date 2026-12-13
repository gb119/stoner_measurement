"""Tests for the SequenceEngine."""

from __future__ import annotations

import time

import pytest

from stoner_measurement.core.sequence_engine import SequenceEngine, _to_var_name
from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.command.details import DetailsCommand
from stoner_measurement.plugins.sequence import RunSequentiallyPlugin
from stoner_measurement.plugins.trace import DummyPlugin

# ---------------------------------------------------------------------------
# _to_var_name helper
# ---------------------------------------------------------------------------


class TestToVarName:
    def test_lowercase(self):
        assert _to_var_name("Dummy") == "dummy"

    def test_spaces_to_underscores(self):
        assert _to_var_name("My Plugin") == "my_plugin"

    def test_hyphens_to_underscores(self):
        assert _to_var_name("Hall-Effect") == "hall_effect"

    def test_already_lower(self):
        assert _to_var_name("already_lower") == "already_lower"


# ---------------------------------------------------------------------------
# SequenceEngine basic lifecycle
# ---------------------------------------------------------------------------


class TestSequenceEngineLifecycle:
    def test_creates_engine(self, engine):
        assert engine is not None

    def test_not_running_initially(self, engine):
        assert not engine.is_running

    def test_not_paused_initially(self, engine):
        assert not engine.is_paused

    def test_namespace_has_builtins(self, engine):
        ns = engine.namespace
        assert "__builtins__" in ns

    def test_namespace_has_numpy(self, engine):
        ns = engine.namespace
        assert "np" in ns

    def test_namespace_has_numpy_functions(self, engine):
        ns = engine.namespace
        assert "sin" in ns
        assert "sqrt" in ns
        assert "linspace" in ns

    def test_namespace_injects_wait_for_plot_ready(self, engine):
        ns = engine.namespace
        assert "wait_for_plot_ready" in ns
        assert callable(ns["wait_for_plot_ready"])

    def test_shutdown_is_idempotent(self, qapp):
        eng = SequenceEngine()
        eng.shutdown()
        eng.shutdown()  # second call should not raise


# ---------------------------------------------------------------------------
# Plugin namespace management
# ---------------------------------------------------------------------------


class TestPluginNamespace:
    def test_add_plugin_appears_in_namespace(self, engine):
        plugin = DummyPlugin()
        engine.add_plugin("dummy", plugin)
        assert "dummy" in engine.namespace
        assert engine.namespace["dummy"] is plugin

    def test_add_plugin_uses_plugin_name(self, engine):
        plugin = DummyPlugin()  # plugin.name == "Dummy"
        engine.add_plugin("my_ep", plugin)
        # var_name derived from plugin.name ("Dummy" → "dummy")
        assert "dummy" in engine.namespace
        # ep alias also added when different
        assert "my_ep" in engine.namespace

    def test_add_plugin_sets_sequence_engine_reference(self, engine):
        plugin = DummyPlugin()
        assert plugin.sequence_engine is None
        engine.add_plugin("dummy", plugin)
        assert plugin.sequence_engine is engine

    def test_remove_plugin_clears_namespace(self, engine):
        plugin = DummyPlugin()
        engine.add_plugin("dummy", plugin)
        engine.remove_plugin("dummy")
        assert "dummy" not in engine.namespace

    def test_remove_plugin_clears_sequence_engine_reference(self, engine):
        plugin = DummyPlugin()
        engine.add_plugin("dummy", plugin)
        engine.remove_plugin("dummy")
        assert plugin.sequence_engine is None

    def test_remove_nonexistent_plugin_noop(self, engine):
        engine.remove_plugin("nonexistent")  # should not raise

    def test_engine_namespace_returns_live_dict(self, engine, qapp):
        plugin = DummyPlugin()
        engine.add_plugin("dummy", plugin)
        # Write a value into the engine namespace directly
        engine._namespace["_test_var"] = 99
        assert plugin.engine_namespace.get("_test_var") == 99

    def test_engine_namespace_detached_returns_empty(self):
        plugin = DummyPlugin()
        assert plugin.engine_namespace == {}


# ---------------------------------------------------------------------------
# REPL command execution
# ---------------------------------------------------------------------------


class TestReplExecution:
    def test_execute_command_assigns_variable(self, engine, qapp):
        engine.execute_command("_x = 42")
        _wait_for_idle(engine, qapp)
        assert engine.namespace.get("_x") == 42

    def test_execute_command_emits_output(self, engine, qapp):
        received: list[str] = []
        engine.output.connect(received.append)
        engine.execute_command("print('hello')")
        _wait_for_idle(engine, qapp)
        assert any("hello" in s for s in received)

    def test_execute_command_emits_expression_result(self, engine, qapp):
        received: list[str] = []
        engine.output.connect(received.append)
        engine.execute_command("1 + 1")
        _wait_for_idle(engine, qapp)
        assert any("2" in s for s in received)

    def test_execute_command_error_emits_error_output(self, engine, qapp):
        errors: list[str] = []
        engine.error_output.connect(errors.append)
        engine.execute_command("1 / 0")
        _wait_for_idle(engine, qapp)
        assert errors

    def test_execute_command_shares_namespace_with_script(self, engine, qapp):
        engine.execute_command("_seq_var = 99")
        _wait_for_idle(engine, qapp)
        engine.run_script("_seq_result = _seq_var + 1")
        _wait_for_script_finished(engine, qapp)
        assert engine.namespace.get("_seq_result") == 100

    def test_print_still_captured_after_script_using_plugin_eval(self, engine, qapp):
        """print() output must arrive via engine.output even after running a script
        that calls plugin.eval().

        Regression test for the bug where asteval.Interpreter.__init__ permanently
        injected its own ``_printer`` into the engine namespace, causing all
        subsequent print() calls to write to the terminal instead of the console.
        """
        plugin = DummyPlugin()
        engine.add_plugin("dummy", plugin)

        # Generate and run the sequence script (DummyPlugin.measure() calls eval).
        code = engine.generate_sequence_code(["dummy"], {"dummy": plugin})
        engine.run_script(code, customised=False)
        _wait_for_script_finished(engine, qapp)

        # After the generated script, print() via execute_command must still be
        # captured by the engine's output signal.
        received: list[str] = []
        engine.output.connect(received.append)
        engine.execute_command("print('hello_after_eval')")
        _wait_for_idle(engine, qapp)

        assert any("hello_after_eval" in s for s in received), (
            "print() output was not captured after running a script that used plugin.eval(). "
            "Likely asteval.Interpreter polluted the engine namespace with its own _printer."
        )


# ---------------------------------------------------------------------------
# Script execution
# ---------------------------------------------------------------------------


class TestScriptExecution:
    def test_run_script_executes_code(self, engine, qapp):
        engine.run_script("_result = 7 * 6")
        _wait_for_script_finished(engine, qapp)
        assert engine.namespace.get("_result") == 42

    def test_run_script_emits_status_running(self, engine, qapp):
        statuses: list[str] = []
        engine.status_changed.connect(statuses.append)
        engine.run_script("import time; time.sleep(0.01)")
        _wait_for_script_finished(engine, qapp)
        assert "Running" in statuses

    def test_run_script_emits_status_idle_on_completion(self, engine, qapp):
        statuses: list[str] = []
        engine.status_changed.connect(statuses.append)
        engine.run_script("pass")
        _wait_for_script_finished(engine, qapp)
        assert "Idle" in statuses

    def test_run_script_reports_current_source_line(self, engine, qapp):
        progress: list[str] = []
        engine.execution_progress.connect(progress.append)

        engine.run_script("first = 1\nsecond = first + 1")
        _wait_for_script_finished(engine, qapp)

        assert "Running — line 1: first = 1" in progress
        assert "Running — line 2: second = first + 1" in progress

    def test_generated_script_progress_identifies_sequence_step(self, engine, qapp):
        plugin = DummyPlugin()
        plugin.instance_name = "source_meter"
        progress: list[str] = []
        engine.execution_progress.connect(progress.append)

        engine.run_script(
            "measurement = 42",
            customised=False,
            line_map={1: plugin},
        )
        _wait_for_script_finished(engine, qapp)

        assert len(progress) == 1
        assert "source_meter" in progress[0]
        assert "line 1: measurement = 42" in progress[0]

    def test_run_script_emits_script_finished(self, engine, qapp):
        finished: list[bool] = []
        engine.script_finished.connect(lambda: finished.append(True))
        engine.run_script("pass")
        _wait_for_script_finished(engine, qapp)
        assert finished

    def test_run_script_captures_stdout(self, engine, qapp):
        received: list[str] = []
        engine.output.connect(received.append)
        engine.run_script("print('from script')")
        _wait_for_script_finished(engine, qapp)
        assert any("from script" in s for s in received)

    def test_run_script_syntax_error_emits_error(self, engine, qapp):
        errors: list[str] = []
        statuses: list[str] = []
        engine.error_output.connect(errors.append)
        engine.status_changed.connect(statuses.append)
        engine.run_script("def (broken:")
        _wait_for_status(engine, qapp, {"Error", "Idle"})
        assert errors or "Error" in statuses

    def test_run_script_runtime_error_emits_error(self, engine, qapp):
        errors: list[str] = []
        engine.error_output.connect(errors.append)
        engine.run_script("raise ValueError('oops')")
        _wait_for_status(engine, qapp, {"Error"})
        assert errors

    def test_stop_interrupts_long_script(self, engine, qapp):
        statuses: list[str] = []
        engine.status_changed.connect(statuses.append)
        engine.run_script("import time\nfor _ in range(1000):\n    time.sleep(0.001)\n")
        time.sleep(0.02)  # let it start
        engine.stop()
        _wait_for_status(engine, qapp, {"Stopped", "Error", "Idle"})
        assert any(s in statuses for s in ("Stopped",))

    def test_empty_script_runs_without_error(self, engine, qapp):
        finished: list[bool] = []
        engine.script_finished.connect(lambda: finished.append(True))
        engine.run_script("")
        deadline = time.monotonic() + _TIMEOUT
        while not finished and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(_POLL)
        assert finished

    def test_validate_script_syntax_emits_step_attributed_error_for_generated_code(self, engine):
        plugin = DummyPlugin()
        plugin.instance_name = "dummy"
        errors: list[str] = []
        engine.error_output.connect(errors.append)

        message = engine.validate_script_syntax(
            "if True print('broken')\n",
            customised=False,
            line_map={1: plugin},
        )

        assert message is not None
        assert "Syntax error in sequence step: dummy (Dummy)" in message
        assert errors == [message]


# ---------------------------------------------------------------------------
# Code generation
# ---------------------------------------------------------------------------


class TestCodeGeneration:
    @pytest.mark.parametrize(
        ("hook", "activity"),
        [
            ("validate_sequence_position", "checking its position in the sequence"),
            ("generate_instantiation_code", "generating instantiation code"),
            ("generate_action_code", "generating action code"),
            ("generate_finally_code", "generating cleanup code"),
        ],
    )
    def test_generation_error_names_nested_step_and_preserves_exception(
        self, engine, monkeypatch, hook, activity
    ):
        parent = RunSequentiallyPlugin()
        child = DummyPlugin()
        child.instance_name = "nested_measurement"
        original_error = OSError("sample configuration unavailable")

        def fail(*_args):
            raise original_error

        monkeypatch.setattr(child, hook, fail)
        with pytest.raises(OSError, match="sample configuration unavailable") as failure:
            engine.generate_sequence_code([(parent, [child])], {})

        assert failure.value is original_error
        assert failure.value.__notes__ == [
            f"Sequence step nested_measurement ({child.name}) while {activity}."
        ]

    def test_empty_steps_returns_comment(self, engine):
        code = engine.generate_sequence_code([], {})
        assert "No sequence steps" in code

    def test_trace_plugin_generates_lifecycle_api(self, engine):
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code = engine.generate_sequence_code(["dummy"], plugins)
        assert "dummy.connect()" in code
        assert "dummy.configure()" in code
        assert "dummy.data = dummy.measure({})" in code
        assert "for channel" not in code
        assert "dummy.disconnect()" in code

    def test_variable_name_in_generated_code(self, engine):
        plugin = DummyPlugin()  # name == "Dummy"
        plugins = {"dummy": plugin}
        code = engine.generate_sequence_code(["dummy"], plugins)
        assert "dummy" in code

    def test_command_only_sequence_drains_provider_operations(self, engine):
        plugin = DetailsCommand()
        plugin.user = "Alice"
        plugin.sample = "S1"
        plugin.project = "P1"
        code = engine.generate_sequence_code(["details"], {"details": plugin})

        assert "details.configure()" in code
        assert "finally:\n    try:\n        _finish_current_operations()" in code

    def test_unknown_ep_name_produces_no_steps_comment(self, engine):
        code = engine.generate_sequence_code(["nonexistent"], {})
        assert "No sequence steps" in code

    def test_return_line_map_false_returns_string(self, engine):
        plugin = DummyPlugin()
        result = engine.generate_sequence_code(["dummy"], {"dummy": plugin})
        assert isinstance(result, str)

    def test_return_line_map_true_returns_tuple(self, engine):
        plugin = DummyPlugin()
        result = engine.generate_sequence_code(
            ["dummy"], {"dummy": plugin}, return_line_map=True
        )
        assert isinstance(result, tuple)
        assert len(result) == 2
        code, line_map = result
        assert isinstance(code, str)
        assert isinstance(line_map, dict)

    def test_line_map_code_matches_plain_code(self, engine):
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code_plain = engine.generate_sequence_code(["dummy"], plugins)
        code_mapped, _ = engine.generate_sequence_code(
            ["dummy"], plugins, return_line_map=True
        )
        assert code_plain == code_mapped

    def test_line_map_covers_action_lines(self, engine):
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        _, line_map = engine.generate_sequence_code(
            ["dummy"], plugins, return_line_map=True
        )
        assert line_map, "line_map should not be empty for a non-empty sequence"
        # Every entry in the map should point to the dummy plugin.
        assert all(v is plugin for v in line_map.values())

    def test_line_map_keys_are_valid_line_numbers(self, engine):
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code, line_map = engine.generate_sequence_code(
            ["dummy"], plugins, return_line_map=True
        )
        source_lines = code.splitlines()
        total_lines = len(source_lines)
        for lineno in line_map:
            assert 1 <= lineno <= total_lines, f"Line {lineno} out of range 1..{total_lines}"

    def test_line_map_lines_are_action_code(self, engine):
        """Lines in the map should be inside the try: block (action code)."""
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code, line_map = engine.generate_sequence_code(
            ["dummy"], plugins, return_line_map=True
        )
        source_lines = code.splitlines()
        for lineno in line_map:
            line = source_lines[lineno - 1]
            assert line.startswith("    "), (
                f"Action line {lineno} should be indented: {line!r}"
            )

    def test_line_map_empty_for_empty_steps(self, engine):
        _, line_map = engine.generate_sequence_code([], {}, return_line_map=True)
        assert line_map == {}

    def test_line_map_empty_for_unknown_plugin(self, engine):
        _, line_map = engine.generate_sequence_code(
            ["nonexistent"], {}, return_line_map=True
        )
        assert line_map == {}

    def test_line_map_two_steps_both_attributed(self, engine):
        plugin_a = DummyPlugin()
        plugin_a._instance_name = "alpha"
        plugin_b = DummyPlugin()
        plugin_b._instance_name = "beta"
        plugins = {"alpha": plugin_a, "beta": plugin_b}
        _, line_map = engine.generate_sequence_code(
            ["alpha", "beta"], plugins, return_line_map=True
        )
        attributed_plugins = set(line_map.values())
        assert plugin_a in attributed_plugins
        assert plugin_b in attributed_plugins

    def test_return_line_map_formats_backslash_continuation_code(self, engine):
        class BackslashContinuationPlugin(DummyPlugin):
            def generate_action_code(self, indent, sub_steps, render_sub_step):
                prefix = "    " * indent
                continuation = prefix + "total = values[0] + \\"
                return [
                    prefix + "values=[1,2,3]",
                    continuation,
                    prefix + "    values[1] + values[2]",
                    prefix + "result   =   total",
                ]

        plugin = BackslashContinuationPlugin()
        code, line_map = engine.generate_sequence_code(
            [plugin], {"dummy": plugin}, return_line_map=True
        )

        assert "values = [1, 2, 3]" in code
        assert "result = total" in code
        assert "result   =   total" not in code
        assert "__SM_" not in code
        assert line_map
        compile(code, "<test>", "exec")

    def test_phase0_instantiation_imports_emitted(self, engine):
        """Phase 0 should include the BasePlugin import."""
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code = engine.generate_sequence_code(["dummy"], plugins)
        assert "import json as _json" not in code
        assert "from stoner_measurement.plugins.base_plugin import BasePlugin as _BasePlugin" in code

    def test_phase0_instantiation_conditional_guard(self, engine):
        """Phase 0 should use a globals() guard for each plugin."""
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code = engine.generate_sequence_code(["dummy"], plugins)
        assert 'if "dummy" not in globals():' in code

    def test_phase0_instantiation_uses_from_json(self, engine):
        """Phase 0 should reconstruct the plugin via _BasePlugin.from_json."""
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code = engine.generate_sequence_code(["dummy"], plugins)
        assert "_BasePlugin.from_json" in code
        assert "_json.loads" not in code

    def test_phase0_instantiation_embeds_class_path(self, engine):
        """Phase 0 JSON payload must include the plugin class path."""
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code = engine.generate_sequence_code(["dummy"], plugins)
        # The class path comes from BasePlugin.to_json() "class" key.
        cls = type(plugin)
        expected_class = f"{cls.__module__}:{cls.__qualname__}"
        assert expected_class in code

    def test_phase0_precedes_connect_phase(self, engine):
        """The instantiation block must appear before the connect() calls."""
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code = engine.generate_sequence_code(["dummy"], plugins)
        instantiation_pos = code.index('if "dummy" not in globals():')
        connect_pos = code.index("dummy.connect()")
        assert instantiation_pos < connect_pos

    def test_phase0_multiple_plugins_each_have_guard(self, engine):
        """Every plugin in the sequence should have its own instantiation guard."""
        plugin_a = DummyPlugin()
        plugin_a._instance_name = "alpha"
        plugin_b = DummyPlugin()
        plugin_b._instance_name = "beta"
        plugins = {"alpha": plugin_a, "beta": plugin_b}
        code = engine.generate_sequence_code(["alpha", "beta"], plugins)
        assert 'if "alpha" not in globals():' in code
        assert 'if "beta" not in globals():' in code

    def test_phase0_not_emitted_for_empty_steps(self, engine):
        """The instantiation block should not appear when there are no steps."""
        code = engine.generate_sequence_code([], {})
        assert "_BasePlugin.from_json" not in code


# ---------------------------------------------------------------------------
# Exception reporting
# ---------------------------------------------------------------------------


class TestExceptionReporting:
    def test_customised_script_error_shows_sequence_traceback(self, engine, qapp):
        """Customised-script exceptions should show a filtered traceback header."""
        errors: list[str] = []
        engine.error_output.connect(errors.append)
        engine.run_script("raise ValueError('test error')", customised=True)
        _wait_for_status(engine, qapp, {"Error"})
        assert errors, "error_output should have been emitted"
        combined = "\n".join(errors)
        assert "Traceback (in sequence script):" in combined
        assert "ValueError" in combined
        assert "test error" in combined

    def test_customised_script_error_contains_source_line(self, engine, qapp):
        """Customised-script traceback should include the errant source line."""
        errors: list[str] = []
        engine.error_output.connect(errors.append)
        script = "x = 1\nraise RuntimeError('boom')\ny = 2\n"
        engine.run_script(script, customised=True)
        _wait_for_status(engine, qapp, {"Error"})
        combined = "\n".join(errors)
        # The traceback should reference the script filename
        assert "<sequence>" in combined
        assert "boom" in combined

    def test_customised_script_no_internal_engine_frames(self, engine, qapp):
        """Customised-script tracebacks should not include engine module frames."""
        errors: list[str] = []
        engine.error_output.connect(errors.append)
        engine.run_script("raise ValueError('oops')", customised=True)
        _wait_for_status(engine, qapp, {"Error"})
        combined = "\n".join(errors)
        assert "sequence_engine.py" not in combined

    def test_non_customised_script_reports_plugin_name(self, engine, qapp, monkeypatch):
        """Auto-generated script exceptions should name the responsible plugin."""
        # Display selection is covered with a live GUI host in integration tests.
        monkeypatch.setitem(engine._namespace, "select_display_plugin", lambda _factory: None)
        plugin = DummyPlugin()
        engine.add_plugin("dummy", plugin)
        plugins = {"dummy": plugin}
        # Build a script that will raise an error at a known action line.
        code, line_map = engine.generate_sequence_code(
            ["dummy"], plugins, return_line_map=True
        )
        # Inject an error at the first mapped action using its generated indentation.
        action_lineno = min(line_map)
        source_lines = code.splitlines()
        action = source_lines[action_lineno - 1]
        indent = action[: len(action) - len(action.lstrip())]
        source_lines[action_lineno - 1] = f"{indent}raise RuntimeError('plugin error')"
        bad_script = "\n".join(source_lines)

        errors: list[str] = []
        engine.error_output.connect(errors.append)
        engine.run_script(bad_script, customised=False, line_map=line_map)
        _wait_for_status(engine, qapp, {"Error"})
        combined = "\n".join(errors)
        assert "Error in sequence step:" in combined
        assert plugin.instance_name in combined
        assert "RuntimeError" in combined

    def test_non_customised_script_no_line_map_falls_back(self, engine, qapp):
        """Without a line_map, auto-generated errors emit a regular traceback."""
        errors: list[str] = []
        engine.error_output.connect(errors.append)
        engine.run_script("raise ValueError('fallback')", customised=False, line_map=None)
        _wait_for_status(engine, qapp, {"Error"})
        combined = "\n".join(errors)
        assert "ValueError" in combined

    def test_non_customised_infra_error_falls_back_to_traceback(self, engine, qapp):
        """Errors outside action lines (e.g. on line 1) should emit a full traceback."""
        plugin = DummyPlugin()
        plugins = {"dummy": plugin}
        code, line_map = engine.generate_sequence_code(
            ["dummy"], plugins, return_line_map=True
        )
        # Replace line 1 (header comment) with a raise — not in line_map.
        source_lines = code.splitlines()
        source_lines[0] = "raise RuntimeError('infra error')"
        bad_script = "\n".join(source_lines)

        errors: list[str] = []
        engine.error_output.connect(errors.append)
        engine.run_script(bad_script, customised=False, line_map=line_map)
        _wait_for_status(engine, qapp, {"Error"})
        combined = "\n".join(errors)
        # Falls back to full traceback — line_map has no entry for line 1
        assert "RuntimeError" in combined


# ---------------------------------------------------------------------------
# Data catalogs (_traces / _values)
# ---------------------------------------------------------------------------


class TestDataCatalogs:
    def test_traces_catalog_empty_before_plugins(self, engine):
        assert engine.traces_catalog == {}

    def test_values_catalog_empty_before_plugins(self, engine):
        assert engine.values_catalog == {}

    def test_namespace_has_traces_key(self, engine):
        assert "_traces" in engine.namespace

    def test_namespace_has_values_key(self, engine):
        assert "_values" in engine.namespace

    def test_add_trace_plugin_populates_traces_catalog(self, engine):
        plugin = DummyPlugin()
        engine.update_step_plugin_catalog([plugin])
        cat = engine.traces_catalog
        assert len(cat) > 0

    def test_trace_catalog_key_format(self, engine):
        plugin = DummyPlugin()
        engine.update_step_plugin_catalog([plugin])
        cat = engine.traces_catalog
        assert "dummy:Dummy" in cat

    def test_trace_catalog_value_is_expression(self, engine):
        plugin = DummyPlugin()
        engine.update_step_plugin_catalog([plugin])
        assert engine.traces_catalog["dummy:Dummy"] == "dummy.data['Dummy']"

    def test_clear_step_catalog_clears_traces_catalog(self, engine):
        plugin = DummyPlugin()
        engine.update_step_plugin_catalog([plugin])
        engine.update_step_plugin_catalog([])
        assert engine.traces_catalog == {}

    def test_step_plugin_rename_updates_traces_catalog(self, engine):
        plugin = DummyPlugin()
        engine.update_step_plugin_catalog([plugin])
        plugin._instance_name = "my_dummy"
        engine.update_step_plugin_catalog([plugin])
        cat = engine.traces_catalog
        assert "my_dummy:Dummy" in cat
        assert "dummy:Dummy" not in cat

    def test_traces_catalog_in_namespace_is_live(self, engine):
        plugin = DummyPlugin()
        engine.update_step_plugin_catalog([plugin])
        assert engine._namespace["_traces"] == engine.traces_catalog

    def test_values_catalog_populated_by_state_plugin(self, engine):
        from stoner_measurement.plugins.state_control import CounterPlugin
        plugin = CounterPlugin()
        engine.update_step_plugin_catalog([plugin])
        cat = engine.values_catalog
        assert len(cat) > 0
        assert any("counter" in k for k in cat)

    def test_values_catalog_entries_preserve_expression_and_units(self, engine):
        class UnitPlugin(BasePlugin):
            @property
            def name(self):
                return "Unit output"

            def reported_values(self):
                return {"unit_output:Voltage": "unit_output.value"}

            def reported_value_units(self):
                return {"unit_output:Voltage": "V"}

        engine.update_step_plugin_catalog([UnitPlugin()])

        entry = engine.values_catalog["unit_output:Voltage"]
        assert entry == "unit_output.value"
        assert entry.units == "V"

    def test_collecting_state_plugin_populates_traces_catalog(self, engine):
        from stoner_measurement.plugins.state_scan import CounterPlugin

        plugin = CounterPlugin()
        plugin.collect_data = True
        engine.update_step_plugin_catalog([plugin])
        cat = engine.traces_catalog
        key = f"{plugin.instance_name}.data"
        assert cat[key] == f"{plugin.instance_name}.data"

    def test_non_collecting_state_plugin_does_not_report_trace(self, engine):
        from stoner_measurement.plugins.state_scan import CounterPlugin

        plugin = CounterPlugin()
        plugin.collect_data = False
        engine.update_step_plugin_catalog([plugin])
        key = f"{plugin.instance_name}.data"
        assert key not in engine.traces_catalog

    def test_trace_catalog_changed_emits_rebuilt_catalog(self, engine):
        from stoner_measurement.plugins.state_scan import CounterPlugin

        plugin = CounterPlugin()
        plugin.collect_data = True
        catalogs = []
        engine.traces_catalog_changed.connect(catalogs.append)

        engine.update_step_plugin_catalog([plugin])

        assert catalogs[-1] == {"counter.data": "counter.data"}

    def test_enabling_state_collection_refreshes_trace_catalog(self, engine):
        from stoner_measurement.plugins.state_scan import CounterPlugin

        plugin = CounterPlugin()
        plugin.collect_data = False
        engine.add_plugin("counter", plugin)
        engine.update_step_plugin_catalog([plugin])
        assert "counter.data" not in engine.traces_catalog

        plugin.collect_data = True

        assert engine.traces_catalog["counter.data"] == "counter.data"

    def test_values_catalog_includes_trace_statistics_when_enabled(self, engine):
        plugin = DummyPlugin()
        plugin._set_report_channel_statistics(True)
        engine.update_step_plugin_catalog([plugin])
        cat = engine.values_catalog
        assert "dummy:Dummy mean" in cat
        assert "dummy:Dummy std" in cat
        assert cat["dummy:Dummy mean"].units == "V"
        assert cat["dummy:Dummy std"].units == "V"

    def test_multiple_plugins_merged_in_catalogs(self, engine):
        from stoner_measurement.plugins.state_control import CounterPlugin
        trace_plugin = DummyPlugin()
        state_plugin = CounterPlugin()
        engine.update_step_plugin_catalog([trace_plugin, state_plugin])
        assert len(engine.traces_catalog) > 0
        assert len(engine.values_catalog) > 0

    def test_add_plugin_does_not_populate_traces_catalog(self, engine):
        """Base plugins registered via add_plugin do not contribute to the catalog."""
        plugin = DummyPlugin()
        engine.add_plugin("dummy", plugin)
        assert engine.traces_catalog == {}

    def test_update_step_plugin_catalog_includes_step_traces(self, engine):
        step = DummyPlugin()
        engine.update_step_plugin_catalog([step])
        assert "dummy:Dummy" in engine.traces_catalog

    def test_update_step_plugin_catalog_persists_across_add_plugin(self, engine):
        """Step plugin contributions survive a subsequent add_plugin call."""
        step = DummyPlugin()
        engine.update_step_plugin_catalog([step])
        from stoner_measurement.plugins.state_control import CounterPlugin
        engine.add_plugin("counter", CounterPlugin())
        assert "dummy:Dummy" in engine.traces_catalog

    def test_update_step_plugin_catalog_persists_across_remove_plugin(self, engine):
        """Step plugin contributions survive a remove_plugin call."""
        step = DummyPlugin()
        engine.update_step_plugin_catalog([step])
        base = DummyPlugin()
        engine.add_plugin("base_dummy", base)
        engine.remove_plugin("base_dummy")
        assert "dummy:Dummy" in engine.traces_catalog

    def test_update_step_plugin_catalog_replaces_previous_steps(self, engine):
        """Calling update_step_plugin_catalog again replaces the previous step list."""
        from stoner_measurement.plugins.state_control import CounterPlugin
        step_a = DummyPlugin()
        engine.update_step_plugin_catalog([step_a])
        assert "dummy:Dummy" in engine.traces_catalog
        step_b = CounterPlugin()
        engine.update_step_plugin_catalog([step_b])
        assert "dummy:Dummy" not in engine.traces_catalog
        assert any("counter" in k for k in engine.values_catalog)

    def test_all_plugins_returns_base_and_step_plugins(self, engine):
        base = DummyPlugin()
        step = DummyPlugin()
        engine.add_plugin("base_dummy", base)
        engine.update_step_plugin_catalog([step])
        plugins = engine.all_plugins()
        assert base in plugins
        assert step in plugins

    def test_all_plugins_deduplicates_same_instance(self, engine):
        """A plugin that appears as both base and step is returned only once."""
        plugin = DummyPlugin()
        engine.add_plugin("dummy", plugin)
        engine.update_step_plugin_catalog([plugin])
        plugins = engine.all_plugins()
        assert plugins.count(plugin) == 1

    def test_all_plugins_empty_when_no_plugins(self, engine):
        assert engine.all_plugins() == []

    # ------------------------------------------------------------------
    # sequence_plugins
    # ------------------------------------------------------------------

    def test_sequence_plugins_returns_base_plugins_always(self, engine):
        """Base plugins added via add_plugin are always in sequence_plugins."""
        base = DummyPlugin()
        engine.add_plugin("base", base)
        assert base in engine.sequence_plugins()

    def test_sequence_plugins_excludes_step_plugins_before_sequence_code(self, engine):
        """Step catalog plugins not yet in any sequence are excluded."""
        step = DummyPlugin()
        engine.update_step_plugin_catalog([step])
        assert step not in engine.sequence_plugins()

    def test_sequence_plugins_includes_step_after_generate_sequence_code(self, engine):
        """Step plugins appear after generate_sequence_code includes them."""
        step = DummyPlugin()
        engine.update_step_plugin_catalog([step])
        engine.generate_sequence_code([step], {"step": step})
        assert step in engine.sequence_plugins()

    def test_sequence_plugins_clears_steps_when_generating_empty_sequence(self, engine):
        """Generating an empty sequence clears any previously tracked step plugins."""
        step = DummyPlugin()
        engine.update_step_plugin_catalog([step])
        engine.generate_sequence_code([step], {"step": step})
        assert step in engine.sequence_plugins()
        engine.generate_sequence_code([], {})
        assert step not in engine.sequence_plugins()

    def test_sequence_plugins_excludes_step_not_in_tree(self, engine):
        """Step plugins not in the sequence tree are excluded even when catalogued."""
        in_seq = DummyPlugin()
        not_in_seq = DummyPlugin()
        engine.update_step_plugin_catalog([in_seq, not_in_seq])
        engine.generate_sequence_code([in_seq], {"in_seq": in_seq})
        plugins = engine.sequence_plugins()
        assert in_seq in plugins
        assert not_in_seq not in plugins

    def test_sequence_plugins_deduplicates(self, engine):
        """A plugin that is both base and in-sequence appears only once."""
        plugin = DummyPlugin()
        engine.add_plugin("dual", plugin)
        engine.update_step_plugin_catalog([plugin])
        engine.generate_sequence_code([plugin], {"dual": plugin})
        assert engine.sequence_plugins().count(plugin) == 1

    def test_sequence_plugins_includes_member_plugins_recursively(self, engine):
        """member_plugins() is called recursively to expand container plugins."""
        inner = DummyPlugin()
        inner.instance_name = "inner"

        class _ContainerPlugin(DummyPlugin):
            def member_plugins(self):
                return [inner]

        outer = _ContainerPlugin()
        outer.instance_name = "outer"
        engine.update_step_plugin_catalog([outer])
        engine.generate_sequence_code([outer], {"outer": outer})
        plugins = engine.sequence_plugins()
        assert outer in plugins
        assert inner in plugins

    def test_plot_widget_initially_none(self, engine):
        """plot_widget is None before being set by the application."""
        assert engine.plot_widget is None

    def test_plot_widget_can_be_set_and_read(self, engine):
        """plot_widget stores the reference assigned to it."""
        from unittest.mock import MagicMock

        mock_pw = MagicMock()
        engine.plot_widget = mock_pw
        assert engine.plot_widget is mock_pw

    def test_plot_widget_can_be_cleared(self, engine):
        """plot_widget can be reset to None."""
        from unittest.mock import MagicMock

        engine.plot_widget = MagicMock()
        engine.plot_widget = None
        assert engine.plot_widget is None

    def test_wait_for_plot_ready_returns_true_when_plot_idle(self, engine):
        class _IdlePlotWidget:
            def is_busy_for_data(self) -> bool:
                return False

        engine.plot_widget = _IdlePlotWidget()
        assert engine.wait_for_plot_ready(timeout=0.01, poll_interval=0.001) is True

    def test_wait_for_plot_ready_times_out_when_plot_busy(self, engine):
        class _BusyPlotWidget:
            def is_busy_for_data(self) -> bool:
                return True

        engine.plot_widget = _BusyPlotWidget()
        assert engine.wait_for_plot_ready(timeout=0.01, poll_interval=0.001) is False

    def test_wait_for_plot_ready_timeout_none_waits_until_ready(self, engine):
        import threading

        class _BusyThenIdlePlotWidget:
            def __init__(self):
                self._busy = True

            def is_busy_for_data(self) -> bool:
                return self._busy

        widget = _BusyThenIdlePlotWidget()
        engine.plot_widget = widget

        def _release_busy_flag() -> None:
            time.sleep(0.02)
            widget._busy = False

        release_thread = threading.Thread(target=_release_busy_flag, daemon=True)
        release_thread.start()
        started = time.monotonic()
        assert engine.wait_for_plot_ready(timeout=None, poll_interval=0.001) is True
        elapsed = time.monotonic() - started
        release_thread.join(timeout=1.0)
        # Verify waiting occurred; exact timing is platform and scheduler dependent.
        assert elapsed >= 0.01

    def test_wait_for_plot_ready_returns_false_when_stop_requested(self, engine):
        import threading

        class _BusyPlotWidget:
            def is_busy_for_data(self) -> bool:
                return True

        engine.plot_widget = _BusyPlotWidget()

        def _request_stop() -> None:
            time.sleep(0.02)
            engine.stop()

        stop_thread = threading.Thread(target=_request_stop, daemon=True)
        stop_thread.start()
        assert engine.wait_for_plot_ready(timeout=None, poll_interval=0.001) is False
        stop_thread.join(timeout=1.0)


_TIMEOUT = 5.0  # seconds
_POLL = 0.02


def _wait_for_idle(engine: SequenceEngine, qapp, timeout: float = _TIMEOUT) -> None:
    """Wait until the engine has finished processing the most-recently submitted command.

    Uses the ``_completed`` counter on the worker thread so we know the item
    has been fully processed (not just dequeued).
    """
    initial = engine._thread._completed
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if engine._thread._completed > initial:
            # Give Qt a moment to deliver any pending cross-thread signals.
            time.sleep(0.01)
            qapp.processEvents()
            return
        time.sleep(_POLL)


def _wait_for_script_finished(
    engine: SequenceEngine, qapp, timeout: float = _TIMEOUT
) -> None:
    """Wait until the currently running script has finished."""
    initial = engine._thread._completed
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if engine._thread._completed > initial and not engine.is_running:
            # Give Qt a moment to deliver the script_finished signal.
            time.sleep(0.01)
            qapp.processEvents()
            return
        time.sleep(_POLL)


def _wait_for_status(
    engine: SequenceEngine,
    qapp,
    target_statuses: set[str],
    timeout: float = _TIMEOUT,
) -> None:
    """Wait until the engine emits one of the *target_statuses*."""
    received: list[str] = []
    engine.status_changed.connect(received.append)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if any(s in target_statuses for s in received):
            return
        time.sleep(_POLL)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
