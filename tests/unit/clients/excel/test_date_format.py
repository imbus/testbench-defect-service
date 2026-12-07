from datetime import datetime

import pytest
from pydantic import ValidationError

from testbench_defect_service.clients.excel.config import ExcelDefectClientConfig
from testbench_defect_service.clients.excel.date_format import parse_date_pattern

_VALUE = datetime(2024, 3, 4, 15, 6, 7, 890123)  # noqa: DTZ001 - file times are naive


@pytest.mark.unit
class TestJavaDatePatterns:
    """`simpleDateFormat` is a Java `SimpleDateFormat` pattern; it is translated token by token
    into one pattern for parsing, one for writing and one for Excel date cells."""

    @pytest.mark.parametrize(
        ("pattern", "written", "excel"),
        [
            ("dd.MM.yyyy", "04.03.2024", "dd.mm.yyyy"),
            ("yyyy-MM-dd HH:mm:ss", "2024-03-04 15:06:07", "yyyy-mm-dd hh:mm:ss"),
            ("dd.MM.yyyy HH:mm:ss.SSS", "04.03.2024 15:06:07.890", "dd.mm.yyyy hh:mm:ss.000"),
            ("yyyy-MM-dd'T'HH:mm:ss", "2024-03-04T15:06:07", 'yyyy-mm-dd"T"hh:mm:ss'),
            ("d.M.yy h:mm a", "4.3.24 3:06 PM", "d.m.yy h:mm AM/PM"),
            ("EEE, dd MMM yyyy", "Mon, 04 Mar 2024", "ddd, dd mmm yyyy"),
            ("EEEE dd MMMM yyyy", "Monday 04 March 2024", "dddd dd mmmm yyyy"),
            ("dd.MM.yyyy 'um' HH 'o''clock'", "04.03.2024 um 15 o'clock", None),
            ("'100%' dd.MM.yyyy", "100% 04.03.2024", '"100%" dd.mm.yyyy'),
        ],
    )
    def test_a_pattern_writes_reads_and_shows_the_same_date(
        self, pattern: str, written: str, excel: str | None
    ):
        translated = parse_date_pattern(pattern)

        assert translated.format(_VALUE) == written
        parsed = datetime.strptime(written, translated.strptime)  # noqa: DTZ007
        assert parsed.date() == _VALUE.date()
        if excel is not None:
            assert translated.excel == excel

    def test_milliseconds_are_read_as_milliseconds(self):
        translated = parse_date_pattern("HH:mm:ss.SSS")

        parsed = datetime.strptime("15:06:07.890", translated.strptime)  # noqa: DTZ007

        assert parsed.microsecond == 890000

    def test_lower_case_mm_without_an_hour_stays_the_month(self):
        """`yyyy-mm-dd` has always been read as a date here; files written so still read."""
        translated = parse_date_pattern("yyyy-mm-dd")

        assert translated.format(_VALUE) == "2024-03-04"
        assert translated.strptime == "%Y-%m-%d"

    @pytest.mark.parametrize("pattern", ["yyyy-MM-dd z", "dd.MM.yyyy G", "ww/yyyy"])
    def test_an_unsupported_letter_is_an_error(self, pattern: str):
        with pytest.raises(ValueError, match="not supported"):
            parse_date_pattern(pattern)

    def test_an_unclosed_quote_is_an_error(self):
        with pytest.raises(ValueError, match="quote is not closed"):
            parse_date_pattern("dd.MM.yyyy 'um")

    def test_the_configuration_refuses_a_pattern_it_cannot_translate(self):
        """Untranslated letters used to end up as text in every date written."""
        with pytest.raises(ValidationError, match="not supported"):
            ExcelDefectClientConfig.model_validate(
                {"excel_file_path": ".", "file_type": ".csv", "simpleDateFormat": "dd.MM.yyyy Z"}
            )
