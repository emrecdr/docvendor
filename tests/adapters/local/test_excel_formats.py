"""Tests for the text that Excel shows for a number."""

from datetime import datetime

import pytest

from docvendor.adapters.sources.local.excel_formats import changes_text, shown_number

WINDOWS = datetime(1899, 12, 30)  # noqa: DTZ001 - Excel has no time zones
OLD_MAC = datetime(1904, 1, 1)  # noqa: DTZ001


@pytest.mark.parametrize(
    ("value", "code", "text"),
    [
        (1200, "General", "1200"),
        (0.977263720980125, "General", "0.977263720980125"),
        (0.30000000000000004, "General", "0.3"),
        (123456789012345678.0, "General", "123456789012346000"),
        (0.0000005, "General", "0.0000005"),
        (1e300, "General", "1e+300"),
        (0.25, "0%", "25%"),
        (0.029035, "0.00%", "2.90%"),
        (7, "0000", "0007"),
        (1234.5, "#,##0.00", "1,234.50"),
        (1234567, "#,##0,", "1,235"),
        (2500000, '0.00,,"M"', "2.50M"),
        (1234, '#,##0.0,"K"', "1.2K"),
        (2.5, "0", "3"),
        # The computer saves 175.455 as this number.
        (175.45499999999998, "0.00", "175.46"),
        (123456789.5, f"0.{'0' * 20}", f"123456789.5{'0' * 19}"),
        (5.1, "0.0#", "5.1"),
        (0.5, "#.0", ".5"),
        (-0.4, "0", "0"),
        (-1234.5, "#,##0.00", "-1,234.50"),
        (-20511, '"$"#,##0.00', "-$20,511.00"),
        (-5, "General", "-5"),
        (-0.4, "0;[Red]0", "0"),
        (5, '0" days"', "5 days"),
        (5, r"0\ \k\g", "5 kg"),
        (1618.5, '"$"#,##0.00', "$1,618.50"),
        (5, "[$€-2] #,##0.00", "€ 5.00"),
        (5, "_-* #,##0.00 €_-", "5.00 €"),
        (-5, "0;(0)", "(5)"),
        # Excel shows this one only in red. Without the sign it would be another number.
        (-5, "$0.00;[Red]$0.00", "-$5.00"),
        (-3, '"▲ "0;"▼ "0', "▼ 3"),
        (-500, '#,##0.00" Dr";#,##0.00" Cr"', "500.00 Cr"),
        (-5, '0.0" kg";[Red]0.0', "-5.0"),
        (5, "0,000", "0,005"),
        (1234567, "0,000", "1,234,567"),
        (0, "#,#00", "00"),
        (0, '_(* #,##0_);_(* \\(#,##0\\);_(* "-"??_);_(@_)', "-"),
        (0, "0;-0;;@", ""),
        (-1, '"Yes";"No";"Off"', "No"),
        (-5, "General;-General", "-5"),
        (5, "@", "5"),
        (46082, "dd/mm/yyyy", "2026-03-01"),
        (46082, "[$-409]mmm\\-yy;@", "2026-03-01"),
        (46082.9999999, "yyyy-mm-dd", "2026-03-01"),
        (46082.5, "m/d/yy h:mm", "2026-03-01 12:00:00"),
        (0.75, "h:mm AM/PM", "18:00:00"),
        (1.5, "[h]:mm", "36:00:00"),
    ],
)
def test_shown_number(value: float, code: str, text: str) -> None:
    assert shown_number(value, code, WINDOWS) == text


def test_the_old_mac_date_system() -> None:
    assert shown_number(44620, "yyyy-mm-dd", OLD_MAC) == "2026-03-01"
    assert shown_number(2_958_000, "yyyy-mm-dd", OLD_MAC) is None  # after the year 9999


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("General", False),
        ("", False),
        ("@", False),
        ("0.00", False),
        ("[$-409]mmm\\-yy;@", False),
        ('_(* #,##0_);_(* \\(#,##0\\);_(* "-"??_);_(@_)', False),
        ("0;0;0;General", False),
        (";;;", True),
        ("0;-0;0;", True),
        ('"ID-"@', True),
    ],
)
def test_a_format_that_hides_or_changes_a_text(code: str, *, expected: bool) -> None:
    assert changes_text(code) is expected


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (0.5, "# ?/?"),
        (1234567, "0.00E+00"),
        (123456789, "000-00-0000"),
        (5, ""),  # the file names only the number of a format that is not known
        (5, "[<10]0.0;0"),
        (5, ";;;"),  # Excel hides the value
        (-5, ";;;"),
        (-5, "0;;;@"),
        (5, f"0{'[' * 1_000_000}"),  # longer than Excel allows, and slow to read
        (0, "yyyy-mm-dd"),  # Excel shows the day 0 of January 1900
        (-1, "yyyy-mm-dd"),
        (99999999, "yyyy-mm-dd"),
        (-1, "[h]:mm"),
        (1e20, "0.00"),
    ],
)
def test_a_format_that_is_not_supported(value: float, code: str) -> None:
    assert shown_number(value, code, WINDOWS) is None
