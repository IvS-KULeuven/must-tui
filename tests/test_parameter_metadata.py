from must_tui.parameter_metadata import metadata_for_provider


def test_metadata_for_provider_takes_the_missions_record():
    other, own = {"provider": "OTHER", "unit": "V"}, {"provider": "PLATO", "unit": "degC"}
    assert metadata_for_provider([other, own], "PLATO") is own
    assert metadata_for_provider([other], "PLATO") is other  # none of its own: the first
    assert metadata_for_provider([], "PLATO") == {}
