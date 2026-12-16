import pytest

from must_tui.plotting import y_limits_from_text


def test_y_limits_from_text_takes_two_increasing_finite_numbers():
    assert y_limits_from_text(" -1.5", "2e3 ") == (-1.5, 2000.0)


@pytest.mark.parametrize(
    ("low", "high", "message"),
    [
        ("", "3", "Enter a number"),
        ("a", "3", "Enter a number"),
        ("3", "3", "less than"),
        ("4", "3", "less than"),
        ("nan", "3", "finite"),
        ("0", "inf", "finite"),
    ],
)
def test_y_limits_from_text_refuses_with_a_message(low, high, message):
    with pytest.raises(ValueError, match=message):
        y_limits_from_text(low, high)
