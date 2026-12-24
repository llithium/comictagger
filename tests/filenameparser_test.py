from __future__ import annotations

import unicodedata

import pytest

import comicapi.comicarchive
import comicapi.filenamelexer
import comicapi.filenameparser
import comicapi.utils
from testing.filenames import newfnames, oldfnames


def test_parser_uses_only_the_explicit_publisher_registry(monkeypatch):
    from comicapi import utils

    filename = "My Series 001 (2020) (TestingPress).cbz"
    monkeypatch.setattr(utils, "publishers", {})
    utils.update_publishers({"TestingPress": {}})
    parsed = utils.parse_filename(
        filename, utils.Parser.COMPLICATED, remove_publisher=True, publisher_names=utils.publishers
    )
    assert parsed["publisher"] == "TestingPress"
    assert parsed["remainder"] == ""

    parsed = utils.parse_filename(filename, utils.Parser.COMPLICATED, remove_publisher=True)
    assert parsed["publisher"] == ""
    assert parsed["remainder"] == "(TestingPress)"


@pytest.mark.parametrize("filename, reason, expected", newfnames)
def test_complicated_file_name_parser(filename, reason, expected, load_publishers):
    protofolius_issue_number_scheme = bool(expected["issue"] and expected["issue"][0].isalpha())
    lex = comicapi.filenamelexer.Lex(filename, protofolius_issue_number_scheme, comicapi.utils.publishers)
    p = comicapi.filenameparser.Parse(
        lex.items,
        first_is_alt=True,
        remove_c2c=True,
        remove_fcbd=True,
        remove_publisher=True,
        protofolius_issue_number_scheme=protofolius_issue_number_scheme,
    )
    fp = p.filename_info

    assert fp == expected


@pytest.mark.parametrize("filename, reason, expected", oldfnames)
def test_original_file_name_parser(filename, reason, expected):
    fp = comicapi.utils.parse_filename(filename)
    # These are currently not tracked in this parser
    for s in [
        "title",
        "alternate",
        "publisher",
        "fcbd",
        "c2c",
        "annual",
        "volume_count",
        "remainder",
        "format",
        "archive",
    ]:
        del expected[s]
        del fp[s]

    assert fp == expected


library_names = [
    # The year is when the series started, so it must not be taken for the year of the issue
    ("Batman (1940) Volume 01 Issue 642.cbz", "Batman", "642", "1", "1940", ""),
    ("Gen 13 (1995) Volume 02 Issue 058.cbr", "Gen 13", "58", "2", "1995", ""),
    ("Wildcats Version 3.0 (2002) Volume 03 Issue 010.cbr", "Wildcats Version 3.0", "10", "3", "2002", ""),
    ("Evil Ernie Straight to Hell (1995) Volume 01 Issue -01.cbr", "Evil Ernie Straight to Hell", "-1", "1", "1995", ""),
    ("Lady Death (1994) Volume 01 Issue 0½.cbz", "Lady Death", "½", "1", "1994", ""),
    # A volume without an issue number is the issue
    ("Swamp Thing (2012) Volume 003.cbr", "Swamp Thing", "3", "", "2012", ""),
    ("52 (2007) Volume 003.cbr", "52", "3", "", "2007", ""),
    # A special version is the only issue of its series
    ("Moon Knight (2024) Volume 02 HC.cbz", "Moon Knight", "1", "2", "2024", "Hard-Cover"),
    ("Kingdom Come (DC Black Label Edition) (2019) Volume 01 TPB.cbr", "Kingdom Come (DC Black Label Edition)", "1", "1", "2019", "TPB"),
    ("Untitled (Unknown Year) Volume 01 OS.cbz", "Untitled", "1", "1", None, "One-Shot"),
]  # fmt: skip


@pytest.mark.parametrize("parser", list(comicapi.utils.Parser))
@pytest.mark.parametrize("filename, series, issue, volume, series_year, format", library_names)
def test_kapowarr_library_names(parser, filename, series, issue, volume, series_year, format):
    parsed = comicapi.utils.parse_filename(filename, parser)

    assert (parsed["series"], parsed["issue"], parsed["volume"]) == (series, issue, volume)
    assert parsed.get("series_year") == series_year
    assert parsed["year"] == ""
    assert parsed["format"] == format


def test_ordinary_names_are_not_taken_for_library_names():
    assert comicapi.filenameparser.parse_library_name("Saga 054 (2018) (Digital).cbz") is None
    assert comicapi.filenameparser.parse_library_name("Batman (1940) Volume 01 Issue 642 (Digital).cbz") is None


def test_volume_is_not_read_from_inside_a_word():
    parsed = comicapi.utils.parse_filename("DV8 Gods and Monsters 004 (2010) (Digital).cbz")
    assert (parsed["series"], parsed["issue"], parsed["volume"]) == ("DV8 Gods and Monsters", "4", "")


@pytest.mark.parametrize("parser", list(comicapi.utils.Parser))
def test_decomposed_accents_do_not_split_words(parser):
    filename = unicodedata.normalize("NFD", "Wonder Woman By George Pérez 003 (2016).cbz")
    assert comicapi.utils.parse_filename(filename, parser)["series"] == "Wonder Woman By George Pérez"


def test_library_name_sets_the_series_start_year(tmp_path):
    archive = comicapi.comicarchive.ComicArchive(tmp_path / "Batman (1940) Volume 01 Issue 642.cbz")
    metadata = archive.metadata_from_filename()
    assert metadata.series_start_year == 1940
    assert metadata.year is None
