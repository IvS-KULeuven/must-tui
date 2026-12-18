"""`ParameterCatalog`: the parameter list's content without any widget (what a GUI front-end builds on)."""

import re

import pytest

from must_tui.catalog import ParameterCatalog
from must_tui.series import DerivedParameter


def _catalog(**kwargs) -> ParameterCatalog:
    catalog = ParameterCatalog()
    catalog.parameters = {
        "CNAA0966": {"description": "NC01_CCD1_TS"},
        "CNAA0970": {"description": ""},  # MUST has none: the PCF's
        "CFBA1687": {"description": "CFBA1687"},  # just the name: the PCF's
        "X0000001": {},
    }
    catalog.mib = {
        "CNAA0970": {"description": "NC01_PRT1", "description_2": "NC01 N-FEE PRT 1"},
        "CFBA1687": {"description": "FC2_1_T_CCD_VAL", "description_2": "FC2 AEB1 T_CCD"},
    }
    for name, value in kwargs.items():
        setattr(catalog, name, value)
    catalog.rebuild()
    return catalog


def test_labels_and_descriptions():
    catalog = _catalog()
    assert catalog.all_labels == [
        "CFBA1687 [FC2_1_T_CCD_VAL]",
        "CNAA0966 [NC01_CCD1_TS]",
        "CNAA0970 [NC01_PRT1]",
        "X0000001 [no description]",
    ]
    assert catalog.labels == catalog.all_labels  # no group selected
    assert catalog.name_of("CNAA0970 [NC01_PRT1]") == "CNAA0970"
    assert catalog.name_of("not a label") is None
    assert catalog.search_fields_for("CNAA0970 [NC01_PRT1]") == (
        "CNAA0970 [NC01_PRT1]", "CNAA0970", "NC01_PRT1", "NC01 N-FEE PRT 1"
    )


def test_a_plugin_description_wins_when_it_is_a_non_empty_text():
    def describe(name, metadata, mib_info):
        return {"CNAA0966": "from the plugin", "CNAA0970": "  ", "CFBA1687": 42}.get(name)

    catalog = _catalog()
    catalog.rebuild(describe)
    assert "CNAA0966 [from the plugin]" in catalog.all_labels
    assert "CNAA0970 [NC01_PRT1]" in catalog.all_labels and "CFBA1687 [FC2_1_T_CCD_VAL]" in catalog.all_labels


def test_derived_parameters_are_listed_and_described():
    derived = DerivedParameter("DER_MEAN", "Mean of two", ("CNAA0966", "CNAA0970"), lambda inputs: inputs)
    catalog = _catalog(derived={"DER_MEAN": derived})
    assert "DER_MEAN [derived: Mean of two]" in catalog.all_labels
    assert catalog.names() == {"CNAA0966", "CNAA0970", "CFBA1687", "X0000001", "DER_MEAN"}
    assert catalog.mib_description("DER_MEAN") == "Mean of two"
    assert catalog.mib_description("CFBA1687") == "FC2_1_T_CCD_VAL"
    assert catalog.mib_description("UNKNOWN") == ""


def test_groups_filter_the_labels_and_a_vanished_group_falls_back_to_all():
    catalog = _catalog()
    assert catalog.set_groups({"N-CAM": frozenset({"CNAA0966", "CNAA0970", "NOT_KNOWN"})}) is None
    catalog.group = "N-CAM"
    catalog.apply_group_filter()
    assert catalog.labels == ["CNAA0966 [NC01_CCD1_TS]", "CNAA0970 [NC01_PRT1]"]
    assert [fields[1] for fields in catalog.search_fields] == ["CNAA0966", "CNAA0970"]
    assert catalog.group_sizes() == [("N-CAM", 2)]  # NOT_KNOWN isn't counted

    assert catalog.set_groups({"F-CAM": frozenset({"CFBA1687"})}) == "N-CAM"
    assert catalog.group is None
    catalog.apply_group_filter()
    assert catalog.labels == catalog.all_labels


def test_match_names_over_all_parameters_in_pattern_order():
    catalog = _catalog()
    catalog.set_groups({"F-CAM": frozenset({"CFBA1687"})})
    catalog.group = "F-CAM"
    catalog.apply_group_filter()
    names, unmatched = catalog.match_names(["nc01_prt", "T_CCD|CCD1", "NOTHING"])
    assert names == ["CNAA0970", "CFBA1687", "CNAA0966"]  # whatever the group; no repeats
    assert unmatched == ["NOTHING"]
    with pytest.raises(re.error):
        catalog.match_names(["("])


def test_marks_keep_their_order_and_are_dropped_with_their_parameter():
    catalog = _catalog()
    assert catalog.toggle_mark("CNAA0970") is True
    assert catalog.set_mark("CFBA1687", True) is True
    assert catalog.set_mark("CFBA1687", True) is False  # nothing changed
    assert list(catalog.marked) == ["CNAA0970", "CFBA1687"]
    assert catalog.toggle_mark("CNAA0970") is False and catalog.is_marked("CNAA0970") is False

    catalog.toggle_mark("X0000001")
    del catalog.parameters["X0000001"]
    catalog.rebuild()
    assert list(catalog.marked) == ["CFBA1687"]
    assert catalog.clear_marks() == 1 and catalog.marked == {}


def test_label_of_is_the_reverse_of_name_of():
    catalog = _catalog(derived={"SUM": DerivedParameter("SUM", "a sum", ("CNAA0966",), lambda inputs: None)})
    for label in catalog.all_labels:
        assert catalog.label_of(catalog.name_of(label)) == label
    assert catalog.label_of("CNAA0970") == "CNAA0970 [NC01_PRT1]"
    assert catalog.label_of("SUM") == "SUM [derived: a sum]"
    assert catalog.label_of("UNKNOWN") is None
