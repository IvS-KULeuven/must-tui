"""The Matplotlib legend shows the parameter's MIB description (PCF_DESCR) after its name."""

import asyncio
import datetime as dt
import io
import json

import matplotlib

matplotlib.use("Agg")  # before mpl_plotter imports pyplot: no window in the tests

import must_tui.must_app as must_app
from must_tui.matplotlib_bridge import MatplotlibPlotter, legend_label
from must_tui.mpl_plotter import PlotState
from must_tui.series import DerivedParameter

T0 = dt.datetime(2025, 12, 1)


def _sent(plotter: MatplotlibPlotter) -> dict:
    return json.loads(plotter._stdin.getvalue().strip().splitlines()[-1])


def test_legend_label_adds_a_distinct_description():
    assert legend_label("CFBA1687", "FC2_1_T_CCD_VAL") == "CFBA1687 – FC2_1_T_CCD_VAL"
    assert legend_label("CFBA1687", "  ") == "CFBA1687"
    assert legend_label("CFBA1687", "CFBA1687") == "CFBA1687"


async def _add(plotter, name):
    await plotter.update(name, [T0], [1.0], None)


def test_the_payload_has_a_legend_entry_per_series():
    plotter = MatplotlibPlotter(describe={"CFBA1687": "FC2_1_T_CCD_VAL"}.get)
    plotter._stdin = io.StringIO()
    asyncio.run(_add(plotter, "CFBA1687"))
    asyncio.run(_add(plotter, "UNKNOWN1"))

    payload = _sent(plotter)
    assert payload["labels"] == ["CFBA1687", "UNKNOWN1"]  # the names themselves are unchanged (title, …)
    assert payload["legend"] == ["CFBA1687 – FC2_1_T_CCD_VAL", "UNKNOWN1"]
    assert payload["title"] == "Parameters: CFBA1687, UNKNOWN1"


def test_a_failing_describe_still_plots_with_the_name():
    def broken(_name):
        raise KeyError("boom")

    plotter = MatplotlibPlotter(describe=broken)
    plotter._stdin = io.StringIO()
    asyncio.run(_add(plotter, "CFBA1687"))
    assert _sent(plotter)["legend"] == ["CFBA1687"]


def test_the_window_uses_the_legend_and_falls_back_to_the_labels():
    state = PlotState()
    state.update({"labels": ["A"], "legend": ["A – desc"], "time": [[T0.isoformat()]], "data": [[1.0]]})
    assert state.legend == ["A – desc"]
    state.update({"labels": ["B"], "time": [[T0.isoformat()]], "data": [[1.0]]})  # an older sender
    assert state.legend == ["B"]


def test_the_app_describes_with_the_pcf_description_and_a_derived_parameters_own():
    app = must_app.MUSTApp()
    app.pars_info = {"CFBA1687": {"description": "FC2_1_T_CCD_VAL", "description_2": "FC2 AEB1_T_CCD_VAL …"}}
    app.derived = {"DER_1": DerivedParameter("DER_1", "Mean CCD temperature", ("CFBA1687",), lambda inputs: inputs)}

    describe = app.matplotlib_plotter._description
    assert describe("CFBA1687") == "FC2_1_T_CCD_VAL"
    assert describe("DER_1") == "Mean CCD temperature"
    assert describe("NOT_IN_MIB") == ""
