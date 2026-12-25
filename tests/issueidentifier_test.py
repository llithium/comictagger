from __future__ import annotations

import io
import threading
from unittest.mock import Mock

import pytest
from PIL import Image

import comicapi.genericmetadata
import comicapi.utils
import comictaggerlib.imagehasher
import comictaggerlib.issueidentifier
import comictaggerlib.resulttypes
import testing.comicdata
import testing.comicvine


def test_crop(cbz_double_cover, config, tmp_path, comicvine_api):
    config, definitions = config
    iio = comictaggerlib.issueidentifier.IssueIdentifierOptions(
        series_match_search_thresh=config.Issue_Identifier__series_match_search_thresh,
        series_match_identify_thresh=config.Issue_Identifier__series_match_identify_thresh,
        use_publisher_filter=config.Auto_Tag__use_publisher_filter,
        publisher_filter=config.Auto_Tag__publisher_filter,
        quiet=config.Runtime_Options__quiet,
        cache_dir=config.Runtime_Options__config.user_cache_dir,
        border_crop_percent=config.Issue_Identifier__border_crop_percent,
        talker=comicvine_api,
        tpb_detection=config.Issue_Identifier__tpb_detection,
    )
    ii = comictaggerlib.issueidentifier.IssueIdentifier(iio, None)

    im = Image.open(io.BytesIO(cbz_double_cover.archiver.read_file("double_cover.jpg")))

    cropped = ii._crop_double_page(im)
    original = cbz_double_cover.get_page(0)

    original_hash = comictaggerlib.imagehasher.ImageHasher(data=original).average_hash()
    cropped_hash = comictaggerlib.imagehasher.ImageHasher(image=cropped).average_hash()

    assert original_hash == cropped_hash


@pytest.mark.parametrize("data, expected", testing.comicdata.issueidentifier_score)
def test_get_issue_cover_match_score(cbz, identifier, data, expected):
    def fetch_hash(url, kind):
        return identifier.calculate_hash(
            comictaggerlib.issueidentifier.ImageFetcher(identifier.config.cache_dir).fetch(url), kind=kind
        )

    score = identifier._get_issue_cover_match_score(
        data[0],
        data[1],
        lambda kind: [("Cover 1", identifier.calculate_hash(cbz.get_page(0), kind=kind))],
        fetch_hash,
    )
    assert expected == score


def test_search(cbz, config, comicvine_api):
    config, definitions = config
    iio = comictaggerlib.issueidentifier.IssueIdentifierOptions(
        series_match_search_thresh=config.Issue_Identifier__series_match_search_thresh,
        series_match_identify_thresh=config.Issue_Identifier__series_match_identify_thresh,
        use_publisher_filter=config.Auto_Tag__use_publisher_filter,
        publisher_filter=config.Auto_Tag__publisher_filter,
        quiet=config.Runtime_Options__quiet,
        cache_dir=config.Runtime_Options__config.user_cache_dir,
        border_crop_percent=config.Issue_Identifier__border_crop_percent,
        talker=comicvine_api,
        tpb_detection=config.Issue_Identifier__tpb_detection,
    )
    ii = comictaggerlib.issueidentifier.IssueIdentifier(iio, None)
    result, issues = ii.identify(cbz, cbz.read_tags("cr"))
    cv_expected = comictaggerlib.resulttypes.IssueResult(
        score=comictaggerlib.resulttypes.Score(
            score=0,
            url=testing.comicvine.cv_issue_result["results"]["image"]["super_url"],
            remote_hash=212201432349720,
            local_hash_name="0",
            local_hash=212201432349720,
        ),
        series=comicapi.genericmetadata.ComicSeries(
            id=str(testing.comicvine.cv_volume_result["results"]["id"]),
            name=testing.comicvine.cv_volume_result["results"]["name"],
            count_of_issues=testing.comicvine.cv_volume_result["results"]["count_of_issues"],
            publisher=testing.comicvine.cv_volume_result["results"]["publisher"]["name"],
            start_year=int(testing.comicvine.cv_volume_result["results"]["start_year"]),
            description=testing.comicvine.cv_volume_result["results"]["description"],
            aliases=set(),
            count_of_volumes=None,
            image_url=testing.comicvine.cv_volume_result["results"]["image"]["super_url"],
            format=None,
            web_links=[comicapi.utils.parse_url(testing.comicvine.cv_volume_result["results"]["site_detail_url"])],
        ),
        md=comicapi.genericmetadata.GenericMetadata(
            day=testing.comicvine.date[0],
            month=testing.comicvine.date[1],
            year=testing.comicvine.date[2],
            issue=testing.comicvine.cv_issue_result["results"]["issue_number"],
            issue_id=str(testing.comicvine.cv_issue_result["results"]["id"]),
            series_id=str(testing.comicvine.cv_volume_result["results"]["id"]),
            series_start_year=int(testing.comicvine.cv_volume_result["results"]["start_year"]),
            series=str(testing.comicvine.cv_volume_result["results"]["name"]),
            issue_count=testing.comicvine.cv_volume_result["results"]["count_of_issues"],
            publisher=str(testing.comicvine.cv_volume_result["results"]["publisher"]["name"]),
            title=testing.comicvine.cv_issue_result["results"]["name"],
            data_origin=comicapi.genericmetadata.MetadataOrigin(name="Comic Vine", id="comicvine"),
            description=testing.comicvine.cv_issue_result["results"]["description"],
            web_links=[comicapi.utils.parse_url(testing.comicvine.cv_issue_result["results"]["site_detail_url"])],
            _cover_image=comicapi.genericmetadata.ImageHash(
                Hash=0, Kind="", URL=testing.comicvine.cv_issue_result["results"]["image"]["super_url"]
            ),
        ),
    )
    assert result == comictaggerlib.issueidentifier.Result.single_good_match
    assert issues == [cv_expected]


def test_search_network_failure_is_not_reported_as_no_match(cbz, config, comicvine_api, monkeypatch):
    config, definitions = config
    iio = comictaggerlib.issueidentifier.IssueIdentifierOptions(
        series_match_search_thresh=config.Issue_Identifier__series_match_search_thresh,
        series_match_identify_thresh=config.Issue_Identifier__series_match_identify_thresh,
        use_publisher_filter=config.Auto_Tag__use_publisher_filter,
        publisher_filter=config.Auto_Tag__publisher_filter,
        quiet=config.Runtime_Options__quiet,
        cache_dir=config.Runtime_Options__config.user_cache_dir,
        border_crop_percent=config.Issue_Identifier__border_crop_percent,
        talker=comicvine_api,
        tpb_detection=config.Issue_Identifier__tpb_detection,
    )
    identifier = comictaggerlib.issueidentifier.IssueIdentifier(iio, None)
    monkeypatch.setattr(
        identifier,
        "_search_for_issues",
        lambda terms: (_ for _ in ()).throw(comictaggerlib.issueidentifier.IssueIdentifierNetworkError()),
    )

    result, matches = identifier.identify(cbz, cbz.read_tags("cr"))

    assert result == comictaggerlib.issueidentifier.Result.fetch_data_failure
    assert matches == []


def test_crop_border(cbz, config, comicvine_api):
    config, definitions = config
    iio = comictaggerlib.issueidentifier.IssueIdentifierOptions(
        series_match_search_thresh=config.Issue_Identifier__series_match_search_thresh,
        series_match_identify_thresh=config.Issue_Identifier__series_match_identify_thresh,
        use_publisher_filter=config.Auto_Tag__use_publisher_filter,
        publisher_filter=config.Auto_Tag__publisher_filter,
        quiet=config.Runtime_Options__quiet,
        cache_dir=config.Runtime_Options__config.user_cache_dir,
        border_crop_percent=config.Issue_Identifier__border_crop_percent,
        talker=comicvine_api,
        tpb_detection=config.Issue_Identifier__tpb_detection,
    )
    ii = comictaggerlib.issueidentifier.IssueIdentifier(iio, None)

    # This creates a white square centered on a black background
    bg = Image.new("RGBA", (100, 100), (0, 0, 0, 255))
    fg = Image.new("RGBA", (50, 50), (255, 255, 255, 255))
    bg.paste(fg, (bg.width // 2 - (fg.width // 2), bg.height // 2 - (fg.height // 2)))

    cropped = ii._crop_border(bg, 49)

    assert cropped
    assert cropped.width == fg.width
    assert cropped.height == fg.height
    assert list(cropped.get_flattened_data()) == list(fg.get_flattened_data())


@pytest.fixture
def identifier(config, comicvine_api):
    config, _ = config
    return comictaggerlib.issueidentifier.IssueIdentifier(
        comictaggerlib.issueidentifier.IssueIdentifierOptions(
            series_match_search_thresh=config.Issue_Identifier__series_match_search_thresh,
            series_match_identify_thresh=config.Issue_Identifier__series_match_identify_thresh,
            use_publisher_filter=config.Auto_Tag__use_publisher_filter,
            publisher_filter=config.Auto_Tag__publisher_filter,
            quiet=config.Runtime_Options__quiet,
            cache_dir=config.Runtime_Options__config.user_cache_dir,
            border_crop_percent=config.Issue_Identifier__border_crop_percent,
            talker=comicvine_api,
            tpb_detection=config.Issue_Identifier__tpb_detection,
        ),
        None,
    )


def test_good_match_does_not_load_alternate_pages(identifier, cbz, monkeypatch):
    extra = Mock(side_effect=AssertionError("Alternate pages should remain unread"))
    monkeypatch.setattr(identifier, "_get_extra_images", extra)
    result, matches = identifier.identify(cbz, cbz.read_tags("cr"))
    assert result == comictaggerlib.issueidentifier.Result.single_good_match
    assert matches
    extra.assert_not_called()


def test_fallback_reuses_hashes_and_loads_extra_pages_once(identifier, cbz, monkeypatch):
    calculate_hash = Mock(side_effect=[0, (1 << 64) - 1])
    monkeypatch.setattr(identifier, "calculate_hash", calculate_hash)
    image = Image.new("L", (32, 32))
    extra = Mock(return_value=[("extra", image)])
    issue = comicapi.genericmetadata.GenericMetadata(
        issue="1", _cover_image=comicapi.genericmetadata.ImageHash(URL="", Kind="ahash", Hash=(1 << 64) - 1)
    )
    series = comicapi.genericmetadata.ComicSeries(
        id="test",
        name="Test",
        aliases=set(),
        count_of_issues=1,
        count_of_volumes=None,
        description="",
        image_url="",
        publisher="",
        start_year=None,
        format=None,
    )
    matches, _ = identifier._cover_matching([("cover", image)], extra, [(series, issue)])
    assert calculate_hash.call_count == 2
    extra.assert_called_once_with()
    assert matches[0].distance == 0
    assert matches[0].score.local_hash_name == "extra"


def candidate(id, cover):
    series = comicapi.genericmetadata.ComicSeries(
        id=id,
        name="Test",
        aliases=set(),
        count_of_issues=1,
        count_of_volumes=None,
        description="",
        image_url="",
        publisher="",
        start_year=None,
        format=None,
    )
    issue = comicapi.genericmetadata.GenericMetadata(issue_id=id, issue="1", _cover_image=cover)
    return series, issue


def test_matching_respects_candidate_hash_kind(identifier, cbz, monkeypatch):
    hasher = comictaggerlib.imagehasher.ImageHasher(data=cbz.get_page(0))
    wrong_ahash = hasher.average_hash() ^ ((1 << 64) - 1)
    matching_phash = hasher.perception_hash()
    candidates = [
        candidate("unrelated", comicapi.genericmetadata.ImageHash(Hash=wrong_ahash, Kind="ahash", URL="")),
        candidate("matching", comicapi.genericmetadata.ImageHash(Hash=matching_phash, Kind="phash", URL="")),
    ]
    monkeypatch.setattr(identifier, "_search_for_issues", lambda terms, **kwargs: candidates)

    result, matches = identifier.identify(cbz, cbz.read_tags("cr"))

    assert result == comictaggerlib.issueidentifier.Result.single_good_match
    assert [match.md.issue_id for match in matches] == ["matching"]
    assert matches[0].distance == 0


@pytest.mark.parametrize("remote_first", [True, False], ids=["download-first", "hash-first"])
def test_alternate_cover_order_preserves_exact_match_and_keeps_close_candidates(
    identifier, cbz, monkeypatch, remote_first
):
    primary = comicapi.genericmetadata.ImageHash(Hash=(1 << 64) - 1, Kind="ahash", URL="")
    best_series, best_issue = candidate("exact", primary)
    close_series, close_issue = candidate("close", primary)
    remote_url = "https://example.com/alternate.png"
    downloaded = comicapi.genericmetadata.ImageHash(Hash=0, Kind="", URL=remote_url)
    exact = comicapi.genericmetadata.ImageHash(Hash=0, Kind="ahash", URL="")
    best_issue._alternate_images = [downloaded, exact] if remote_first else [exact, downloaded]
    close_issue._alternate_images = [comicapi.genericmetadata.ImageHash(Hash=0b111, Kind="ahash", URL="")]
    monkeypatch.setattr(
        identifier,
        "_search_for_issues",
        lambda terms, **kwargs: [(best_series, best_issue), (close_series, close_issue)],
    )
    monkeypatch.setattr(comictaggerlib.issueidentifier.ImageFetcher, "fetch", Mock(return_value=b"downloaded"))
    monkeypatch.setattr(identifier, "calculate_hash", lambda data=b"", **kwargs: 0xFF if data else 0)

    result, matches = identifier.identify(cbz, cbz.read_tags("cr"))

    assert result == comictaggerlib.issueidentifier.Result.multiple_good_matches
    assert [(match.md.issue_id, match.distance) for match in matches] == [("exact", 0), ("close", 3)]


def test_identification_reuses_remote_hashes_only_within_the_run(identifier, cbz, monkeypatch):
    fetch = Mock(return_value=cbz.get_page(0))
    monkeypatch.setattr(comictaggerlib.issueidentifier.ImageFetcher, "fetch", fetch)
    cover = comicapi.genericmetadata.ImageHash(Hash=0, Kind="", URL="https://example.com/cover.png")
    monkeypatch.setattr(
        identifier, "_search_for_issues", lambda terms, **kwargs: [candidate("1", cover), candidate("2", cover)]
    )

    for run in (1, 2):
        result, matches = identifier.identify(cbz, cbz.read_tags("cr"))
        assert result == comictaggerlib.issueidentifier.Result.multiple_good_matches
        assert [match.distance for match in matches] == [0, 0]
        assert fetch.call_count == run


def test_cover_network_failure_is_reported_at_identification_boundary(identifier, cbz, monkeypatch):
    fetch = Mock(side_effect=comictaggerlib.issueidentifier.ImageFetcherException("no connection"))
    monkeypatch.setattr(comictaggerlib.issueidentifier.ImageFetcher, "fetch", fetch)
    cover = comicapi.genericmetadata.ImageHash(Hash=0, Kind="", URL="https://example.com/cover.png")
    monkeypatch.setattr(identifier, "_search_for_issues", lambda terms, **kwargs: [candidate("1", cover)])

    assert identifier.identify(cbz, cbz.read_tags("cr")) == (
        comictaggerlib.issueidentifier.Result.fetch_data_failure,
        [],
    )


@pytest.mark.parametrize("cancel_during_download", [False, True])
def test_alternate_cover_download_failure_preserves_primary_match(identifier, cbz, monkeypatch, cancel_during_download):
    alternate_url = "https://example.com/alternate.png"
    series, issue = candidate("primary", comicapi.genericmetadata.ImageHash(Hash=(1 << 64) - 1, Kind="ahash", URL=""))
    issue._alternate_images = [comicapi.genericmetadata.ImageHash(Hash=0, Kind="", URL=alternate_url)]
    monkeypatch.setattr(identifier, "_search_for_issues", lambda terms, **kwargs: [(series, issue)])
    monkeypatch.setattr(identifier, "calculate_hash", lambda **kwargs: 0)

    def fail_download(fetcher, url):
        assert url == alternate_url
        identifier.cancel = cancel_during_download
        raise comictaggerlib.issueidentifier.ImageFetcherException("no connection")

    monkeypatch.setattr(comictaggerlib.issueidentifier.ImageFetcher, "fetch", fail_download)
    metadata = cbz.read_tags("cr")

    if cancel_during_download:
        with pytest.raises(comictaggerlib.issueidentifier.IssueIdentifierCancelled):
            identifier.identify(cbz, metadata)
    else:
        result, matches = identifier.identify(cbz, metadata)
        assert result == comictaggerlib.issueidentifier.Result.single_bad_cover_score
        assert [match.md.issue_id for match in matches] == ["primary"]


def test_cancellation_after_cover_download_propagates(identifier, cbz, monkeypatch):
    monkeypatch.setattr(comictaggerlib.issueidentifier.ImageFetcher, "fetch", Mock(return_value=cbz.get_page(0)))
    cover = comicapi.genericmetadata.ImageHash(Hash=0, Kind="", URL="https://example.com/cover.png")
    monkeypatch.setattr(identifier, "_search_for_issues", lambda terms, **kwargs: [candidate("1", cover)])

    def cancel_after_download(current, total, image):
        if image:
            identifier.cancel = True

    identifier.progress_callback = cancel_after_download
    with pytest.raises(comictaggerlib.issueidentifier.IssueIdentifierCancelled):
        identifier.identify(cbz, cbz.read_tags("cr"))


def test_candidate_covers_download_side_by_side(identifier, cbz, monkeypatch):
    cover_bytes = cbz.get_page(0)
    lock = threading.Lock()
    in_flight = 0
    most = 0
    both_started = threading.Barrier(3, timeout=5)

    def fetch(_self, url):
        nonlocal in_flight, most
        with lock:
            in_flight += 1
            most = max(most, in_flight)
        try:
            both_started.wait()  # only returns once three downloads are running at the same time
        finally:
            with lock:
                in_flight -= 1
        return cover_bytes

    monkeypatch.setattr(comictaggerlib.issueidentifier.ImageFetcher, "fetch", fetch)
    candidates = [
        candidate(str(n), comicapi.genericmetadata.ImageHash(Hash=0, Kind="", URL=f"https://example.com/{n}.jpg"))
        for n in range(3)
    ]
    monkeypatch.setattr(identifier, "_search_for_issues", lambda terms, **kwargs: candidates)

    result, matches = identifier.identify(cbz, cbz.read_tags("cr"))

    assert most == 3
    assert result == comictaggerlib.issueidentifier.Result.multiple_good_matches
    assert sorted(match.md.issue_id for match in matches) == ["0", "1", "2"]


class FakeTalker:
    """Serves series and issues from lists, and records which series were asked for."""

    id = name = "fake"

    def __init__(self, *entries):
        self.entries = entries  # (series, issues)
        self.lookups = []

    def search_for_series(self, name, **kwargs):
        return [series for series, _ in self.entries]

    def fetch_issues_by_series_issue_num_and_year(self, ids, number, year, **kwargs):
        self.lookups.append((ids, number, year))
        return [
            issue
            for series, issues in self.entries
            for issue in issues
            if series.id in ids and issue.issue == number and (year is None or year <= issue.year <= year + 1)
        ]


def entry(id, name, start_year, year, cover_hash, *, number="1", count=50):
    cover = comicapi.genericmetadata.ImageHash(Hash=cover_hash, Kind="ahash", URL="")
    series, issue = candidate(id, cover)
    series.name, series.start_year, series.count_of_issues = name, start_year, count
    issue.issue, issue.year, issue.series_id = number, year, id
    return series, [issue]


GOOD, BAD = 0, (1 << 64) - 1


@pytest.fixture
def identify(identifier, cbz, monkeypatch):
    monkeypatch.setattr(identifier, "calculate_hash", lambda *args, **kwargs: 0)

    def run(talker, **query):
        identifier.talker = talker
        metadata = comicapi.genericmetadata.GenericMetadata(is_empty=False, **query)
        result, matches = identifier.identify(cbz, metadata)
        return result, [match.md.issue_id for match in matches]

    return run


Found = comictaggerlib.issueidentifier.Result


def test_series_year_picks_the_series(identify):
    talker = FakeTalker(
        entry("1940", "Batman", 1940, 2005, GOOD, number="642"), entry("2011", "Batman", 2011, 2065, GOOD, number="642")
    )
    assert identify(talker, series="Batman", issue="642", series_start_year=1940) == (Found.single_good_match, ["1940"])
    assert talker.lookups == [(["1940"], "642", None)]


@pytest.mark.parametrize("query", [{"year": 1940}, {"volume": 1940}], ids=["year", "volume"])
def test_year_in_the_name_can_be_the_series_year(identify, query):
    talker = FakeTalker(entry("1940", "Batman", 1940, 2005, GOOD, number="642"))
    assert identify(talker, series="Batman", issue="642", **query) == (Found.single_good_match, ["1940"])


def test_other_series_are_tried_when_the_series_year_gives_no_good_match(identify):
    talker = FakeTalker(entry("wrong", "Saga", 2011, 2012, BAD), entry("right", "Saga", 2012, 2012, GOOD))
    assert identify(talker, series="Saga", issue="1", series_start_year=2011) == (Found.single_good_match, ["right"])


def test_missing_issue_number_only_matches_one_shots(identify):
    talker = FakeTalker(
        entry("ongoing", "Fangers", 2026, 2026, GOOD), entry("one-shot", "Fangers", 2026, 2026, GOOD, count=1)
    )
    assert identify(talker, series="Fangers", year=2026) == (Found.single_good_match, ["one-shot"])
    assert talker.lookups == [(["one-shot"], "1", 2026)]


def test_joined_words_are_searched_apart(identify):
    talker = FakeTalker(entry("1", "Superman/Gen 13", 2000, 2000, GOOD))
    assert identify(talker, series="SupermanGen 13", issue="1", year=2000) == (Found.single_good_match, ["1"])


def test_the_annual_of_a_year_can_be_its_own_series(identify):
    talker = FakeTalker(entry("1999", "Gen 13 Annual 1999", 1999, 1999, GOOD, count=1))
    for issue, year in (("2", 1999), ("1999", None)):
        assert identify(talker, series="Gen13 Annual", issue=issue, year=year) == (Found.single_good_match, ["1999"])


def test_a_year_read_as_the_issue_number_finds_a_one_shot(identify):
    talker = FakeTalker(entry("1", "Tigress Island", 2026, 2026, GOOD, count=1))
    assert identify(talker, series="Tigress Island", issue="2026") == (Found.single_good_match, ["1"])


def test_an_issue_from_another_year_is_left_for_review(identify):
    talker = FakeTalker(entry("1", "Saga", 2012, 2012, GOOD))
    assert identify(talker, series="Saga", issue="1", year=2019) == (Found.doubtful_good_match, ["1"])


def test_an_issue_from_another_year_needs_the_same_cover(identify):
    talker = FakeTalker(entry("1", "Saga", 2012, 2012, BAD))
    assert identify(talker, series="Saga", issue="1", year=2019) == (Found.no_matches, [])


def test_a_sorting_number_in_front_is_dropped_when_nothing_is_found(identify):
    talker = FakeTalker(entry("1", "Batman", 2011, 2011, GOOD, number="12"))
    assert identify(talker, series="001 - Batman", issue="12", year=2011) == (Found.single_good_match, ["1"])


def test_a_number_that_starts_the_title_is_kept(identify):
    talker = FakeTalker(entry("right", "100 Bullets", 1999, 1999, GOOD), entry("other", "Bullets", 1999, 1999, GOOD))
    assert identify(talker, series="100 Bullets", issue="1", year=1999) == (Found.single_good_match, ["right"])


def test_issue_one_is_tried_when_the_volume_was_a_bad_guess(identify, identifier):
    identifier.config.issue_assumed = True
    talker = FakeTalker(entry("1", "Moon Knight", 2024, 2024, GOOD, count=1))
    assert identify(talker, series="Moon Knight", issue="2", year=2024) == (Found.single_good_match, ["1"])


def test_a_misspelled_title_is_settled_by_the_cover_and_year(identify):
    talker = FakeTalker(entry("right", "Gen 13", 1995, 1996, GOOD), entry("other", "Gen", 1995, 1996, BAD))
    assert identify(talker, series="Gen31", issue="1", year=1996) == (Found.single_good_match, ["right"])
    assert identify(talker, series="Gen31", issue="1", series_start_year=1995) == (Found.single_good_match, ["right"])
    # A reprint has the same cover, so without the year the user decides
    assert identify(talker, series="Gen31", issue="1") == (Found.doubtful_good_match, ["right"])


@pytest.mark.parametrize(
    "different_bits, expected",
    [
        (8, (Found.single_good_match, ["1"])),
        (9, (Found.doubtful_good_match, ["1"])),
        (12, (Found.no_matches, [])),
    ],
)
def test_a_misspelled_title_needs_the_same_cover(identify, different_bits, expected):
    talker = FakeTalker(entry("1", "Gen 13", 1995, 1996, (1 << different_bits) - 1))
    assert identify(talker, series="Gen31", issue="1", year=1996) == expected


def test_a_foreign_edition_from_the_next_year_is_left_for_review(identify):
    talker = FakeTalker(entry("es", "Hellboy: Semilla de Destrucción", 1995, 1995, 0b11111, number="2", count=4))
    assert identify(talker, series="Hellboy", issue="2", year=1994) == (Found.doubtful_good_match, ["es"])


def test_a_guessed_issue_number_prefers_the_series_of_one(identify, identifier):
    talker = FakeTalker(
        entry("series", "Tigress", 2026, 2026, GOOD, count=5), entry("book", "Tigress", 2026, 2026, GOOD, count=1)
    )
    query = {"series": "Tigress", "issue": "1", "year": 2026}
    assert identify(talker, **query)[0] == Found.multiple_good_matches
    identifier.config.issue_assumed = True
    assert identify(talker, **query) == (Found.single_good_match, ["book"])


@pytest.mark.parametrize("pages, expected", [(24, "issue"), (150, "book")])
def test_page_count_tells_an_issue_from_a_collection(identify, identifier, cbz, monkeypatch, pages, expected):
    identifier.tpb_detection = True
    monkeypatch.setattr(type(cbz), "get_number_of_pages", lambda self: pages)
    issue, book = entry("issue", "Saga", 2012, 2012, GOOD), entry("book", "Saga", 2012, 2012, GOOD)
    book[1][0].title = "TPB"
    assert identify(FakeTalker(issue, book), series="Saga", issue="1", year=2012) == (
        Found.single_good_match,
        [expected],
    )


def test_pages_after_the_first_are_compared_in_an_untagged_comic(identifier, cbz, monkeypatch):
    read = []
    monkeypatch.setattr(type(cbz), "get_page", lambda self, index: read.append(index) or b"")
    identifier._get_extra_images(cbz, comicapi.genericmetadata.GenericMetadata())
    assert read == [1, 2]


def test_same_cover_goes_to_the_issue_that_fits_best(identify):
    original, reprint = entry("original", "Saga", 2012, 2012, GOOD), entry("reprint", "Saga", 2013, 2013, GOOD)
    assert identify(FakeTalker(original, reprint), series="Saga", issue="1", year=2012) == (
        Found.single_good_match,
        ["original"],
    )


def test_same_cover_stays_undecided_when_each_issue_fits_in_its_own_way(identify):
    by_year, by_name = (
        entry("year", "Swamp Things", 2012, 2012, GOOD),
        entry("name", "Swamp Thing", 2013, 2013, GOOD),
    )
    result, matches = identify(FakeTalker(by_year, by_name), series="Swamp Thing", issue="1", year=2012)
    assert result == Found.multiple_good_matches
    assert sorted(matches) == ["name", "year"]


@pytest.mark.parametrize(
    "average, perception, expected",
    [(5, 12, 5), (20, 6, 6), (12, 30, 16), (25, 30, 25), (15, 20, 15)],
    ids=["agree", "rescued", "rejected", "both-bad", "unsure"],
)
def test_second_hash_confirms_downloaded_covers(identifier, average, perception, expected):
    assert identifier._confirm_distance(average, perception) == expected


def test_unrelated_downloaded_cover_is_not_a_good_match(identifier, cbz, monkeypatch):
    fetch = Mock(return_value=cbz.get_page(0))
    monkeypatch.setattr(comictaggerlib.issueidentifier.ImageFetcher, "fetch", fetch)
    # The average hashes agree and the perception hashes don't
    monkeypatch.setattr(
        identifier, "calculate_hash", lambda data=b"", image=None, *, kind: BAD if data and kind == "phash" else GOOD
    )
    cover = comicapi.genericmetadata.ImageHash(Hash=0, Kind="", URL="https://example.com/cover.png")
    monkeypatch.setattr(identifier, "_search_for_issues", lambda terms, **kwargs: [candidate("1", cover)])

    result, matches = identifier.identify(cbz, cbz.read_tags("cr"))

    assert result == Found.single_bad_cover_score
    assert fetch.call_count == 1
