from datetime import date, timedelta


def academic_report_dates(start_value, end_value):
    """Validate the inclusive reporting window and cap it at 31 calendar days."""
    end_day = date.fromisoformat(str(end_value or date.today().isoformat()).strip()[:10])
    start_day = date.fromisoformat(str(start_value or (end_day - timedelta(days=6)).isoformat()).strip()[:10])
    if start_day > end_day:
        raise ValueError("Start date cannot be after end date")
    if (end_day - start_day).days > 30:
        raise ValueError("Academic reports can cover a maximum of 31 days")
    return start_day, end_day


def lecture_matches_academic_class(lecture, academic_class):
    """Prefer normalized class IDs and safely support historical snapshot lectures."""
    if lecture.get("class_id") is not None:
        return str(lecture.get("class_id")) == str(academic_class.get("id"))
    return all(
        not str(expected or "").strip()
        or str(expected or "").strip().casefold() == str(actual or "").strip().casefold()
        for expected, actual in (
            (academic_class.get("class_year"), lecture.get("class_year")),
            (academic_class.get("division"), lecture.get("division")),
            (academic_class.get("branch"), lecture.get("branch")),
        )
    )
