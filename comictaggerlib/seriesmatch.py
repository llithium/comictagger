from __future__ import annotations

import difflib

from comicapi import utils
from comicapi.genericmetadata import ComicSeries


def sort_series_results(
    results: list[ComicSeries],
    series_name: str,
    year: int | None,
    *,
    sort_by_year: bool,
    exact_matches_first: bool,
    series_year: int | None = None,
) -> list[ComicSeries]:
    """Best match first. ``year`` is when the issue came out, ``series_year`` when its series started, if known."""
    wanted = utils.title_key(series_name)

    def score(result: ComicSeries) -> tuple[bool, bool, bool, float, int, int]:
        year_compatible = year is None or result.start_year is None or result.start_year <= year
        exact_match = not exact_matches_first or utils.same_title(series_name, result.name)
        same_start = series_year is not None and result.start_year == series_year
        title_score = difflib.SequenceMatcher(None, wanted, utils.title_key(result.name)).ratio()
        issue_count = result.count_of_issues or 0
        start_year = result.start_year or 0
        return (
            year_compatible,
            exact_match,
            same_start,
            title_score,
            start_year if sort_by_year else issue_count,
            issue_count if sort_by_year else start_year,
        )

    return sorted(results, key=score, reverse=True)
