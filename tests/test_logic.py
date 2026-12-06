from datetime import date

import pytest

from berichtsheft import logic, store


def data_with(interval="weekly", start="2025-01-01", reports=()):
    d = store.empty_data()
    d["profile"].update(interval=interval, start_date=start)
    for r in reports:
        store.create_record(d, "reports", r)
    return d


def rep(start, end, **kw):
    return {"datum_start": start, "datum_ende": end, "nummer": 1, **kw}


def test_count_helpers():
    assert logic.count_week_numbers(date(2025, 1, 1), date(2025, 1, 1)) == 1
    assert logic.count_week_numbers(date(2025, 1, 1), date(2025, 1, 6)) == 2
    assert logic.count_week_numbers(date(2025, 1, 6), date(2025, 1, 1)) == 0
    assert logic.count_months(date(2024, 11, 15), date(2025, 2, 1)) == 3
    assert logic.count_business_days(date(2025, 1, 3), date(2025, 1, 6)) == 2  # Fri + Mon


def test_missing_weekly():
    # Training starts Wed 2025-01-01; today is Wed 2025-01-22 (week 4)
    d = data_with(reports=[rep("2025-01-06", "2025-01-10")])
    missing = logic.missing_periods(d, today=date(2025, 1, 22))
    assert missing == [(date(2025, 1, 13), date(2025, 1, 17)), (date(2025, 1, 1), date(2025, 1, 3))]


def test_missing_ignores_trashed_reports():
    d = data_with(reports=[rep("2025-01-06", "2025-01-10", deleted_at="2025-01-11T00:00:00+00:00")])
    assert (date(2025, 1, 6), date(2025, 1, 10)) in logic.missing_periods(d, today=date(2025, 1, 22))


def test_missing_daily_and_monthly():
    d = data_with("daily", "2025-01-02", [rep("2025-01-02", "2025-01-02")])
    assert logic.missing_periods(d, today=date(2025, 1, 7)) == [
        (date(2025, 1, 6), date(2025, 1, 6)),
        (date(2025, 1, 3), date(2025, 1, 3)),
    ]
    d = data_with("monthly", "2024-11-15", [rep("2024-12-01", "2024-12-31")])
    assert logic.missing_periods(d, today=date(2025, 1, 20)) == [(date(2024, 11, 15), date(2024, 11, 30))]


def test_missing_without_start_or_interval():
    assert logic.missing_periods(data_with(start=None), today=date(2025, 5, 1)) == []
    assert logic.missing_periods(data_with(interval="other"), today=date(2025, 5, 1)) == []


def test_current_report():
    d = data_with(reports=[rep("2025-01-13", "2025-01-17")])
    assert logic.current_report(d, today=date(2025, 1, 15))["datum_start"] == "2025-01-13"
    assert logic.current_report(d, today=date(2025, 1, 22)) is None
    d["profile"]["interval"] = "other"
    assert logic.current_report(d, today=date(2025, 1, 15)) is None


def test_defaults_for_date_weekly():
    d = data_with(start="2025-01-01")
    initial = logic.defaults_for_date(d, date(2025, 1, 15))
    assert initial == {
        "jahr": 2025,
        "kalenderwoche": 3,
        "datum_start": "2025-01-13",
        "datum_ende": "2025-01-17",
        "ausbildungswoche": 3,
        "nummer": 3,
    }
    # first week of the training starts on the training's start date
    assert logic.defaults_for_date(d, date(2025, 1, 2))["datum_start"] == "2025-01-01"


def test_new_report_defaults_continue_numbering():
    d = data_with(reports=[rep("2025-01-06", "2025-01-10", nummer=7)])
    assert logic.new_report_defaults(d, today=date(2025, 1, 15))["nummer"] == 8


def test_clean_report():
    d = data_with()
    with pytest.raises(logic.ValidationError) as exc:
        logic.clean_report({"nummer": "x", "datum_start": "2025-01-10", "datum_ende": "2025-01-01"}, d)
    errors = exc.value.errors
    assert set(errors) >= {"nummer", "jahr", "kalenderwoche", "ausbildungswoche", "datum_ende"}
    ok = logic.clean_report(
        {
            "nummer": "1",
            "jahr": 2025,
            "kalenderwoche": 2,
            "ausbildungswoche": 1,
            "datum_start": "2025-01-06",
            "datum_ende": "2025-01-10",
            "betrieb": "a\r\nb",
            "fertig": 1,
        },
        d,
    )
    assert ok["nummer"] == 1 and ok["betrieb"] == "a\nb" and ok["fertig"] is True and ok["unterschrieben"] is False
