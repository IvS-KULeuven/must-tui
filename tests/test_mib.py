import asyncio

from must_tui.mib import read_pcf
from must_tui.must_app import PARAMETER_INFO_FIELDS


def test_read_pcf_keys_match_parameter_info_fields(tmp_path):
    fields = ["XYZ00001", "TEMP_A", "1", "degC"] + [""] * 19 + ["long description"]
    (tmp_path / "pcf.dat").write_text("\t".join(fields) + "\n")
    pcf = asyncio.run(read_pcf(tmp_path / "pcf.dat"))["pcf"]

    entry = next(iter(pcf.values()))

    assert "pfc" in entry
    assert "pcf" not in entry
    assert set(PARAMETER_INFO_FIELDS) <= set(entry)
