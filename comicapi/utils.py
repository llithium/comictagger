"""Some generic utilities"""

# Copyright 2012-2014 ComicTagger Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
from __future__ import annotations

import difflib
import hashlib
import json
import locale
import logging
import os
import pathlib
import platform
import re
import sys
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from enum import Enum, auto
from functools import cache, lru_cache
from itertools import count
from shutil import which  # noqa: F401
from typing import Any, TypeVar, cast

from comicfn2dict import comicfn2dict

import comicapi.data
from comicapi import filenamelexer, filenameparser
from comicapi._url import LocationParseError as LocationParseError  # noqa: F401
from comicapi._url import Url as Url
from comicapi._url import parse_url as parse_url

try:
    import icu

    del icu
    icu_available = True
except ImportError:
    icu_available = False


if sys.version_info < (3, 11):

    def file_digest(fileobj, digest, /, *, _bufsize=2**18):  # type: ignore[no-untyped-def]
        """Hash the contents of a file-like object. Returns a digest object.

        *fileobj* must be a file-like object opened for reading in binary mode.
        It accepts file objects from open(), io.BytesIO(), and SocketIO objects.
        The function may bypass Python's I/O and use the file descriptor *fileno*
        directly.

        *digest* must either be a hash algorithm name as a *str*, a hash
        constructor, or a callable that returns a hash object.
        """
        # On Linux we could use AF_ALG sockets and sendfile() to archive zero-copy
        # hashing with hardware acceleration.
        if isinstance(digest, str):
            digestobj = hashlib.new(digest)
        else:
            digestobj = digest()

        if hasattr(fileobj, "getbuffer"):
            # io.BytesIO object, use zero-copy buffer
            digestobj.update(fileobj.getbuffer())
            return digestobj

        # Only binary files implement readinto().
        if not (hasattr(fileobj, "readinto") and hasattr(fileobj, "readable") and fileobj.readable()):
            raise ValueError(f"'{fileobj!r}' is not a file-like object in binary reading mode.")

        # binary file, socket.SocketIO object
        # Note: socket I/O uses different syscalls than file I/O.
        buf = bytearray(_bufsize)  # Reusable buffer to reduce allocations.
        view = memoryview(buf)
        while True:
            size = fileobj.readinto(buf)
            if size == 0:
                break  # EOF
            digestobj.update(view[:size])

        return digestobj

    class StrEnum(str, Enum):
        """
        Enum where members are also (and must be) strings
        """

        def __new__(cls, *values: Any) -> Any:
            "values must already be of type `str`"
            if len(values) > 3:
                raise TypeError(f"too many arguments for str(): {values!r}")
            if len(values) == 1:
                # it must be a string
                if not isinstance(values[0], str):
                    raise TypeError(f"{values[0]!r} is not a string")
            if len(values) >= 2:
                # check that encoding argument is a string
                if not isinstance(values[1], str):
                    raise TypeError(f"encoding must be a string, not {values[1]!r}")
            if len(values) == 3:
                # check that errors argument is a string
                if not isinstance(values[2], str):
                    raise TypeError("errors must be a string, not %r" % (values[2]))
            value = str(*values)
            member = str.__new__(cls, value)
            member._value_ = value
            return member

        @staticmethod
        def _generate_next_value_(name: str, start: int, count: int, last_values: Any) -> str:
            """
            Return the lower-cased version of the member name.
            """
            return name.lower()

        @classmethod
        def _missing_(cls, value: Any) -> str | None:
            if not isinstance(value, str):
                return None
            if not hasattr(cls, "_lower_members"):
                cls._lower_members = {x.casefold(): x for x in cls}  # type: ignore[attr-defined]
            return cls._lower_members.get(value.casefold(), None)  # type: ignore[attr-defined]

        def __str__(self) -> str:
            return self.value

else:
    from enum import StrEnum as _StrEnum
    from hashlib import file_digest

    class StrEnum(_StrEnum):
        @classmethod
        def _missing_(cls, value: Any) -> str | None:
            if not isinstance(value, str):
                return None
            if not hasattr(cls, "_lower_members"):
                cls._lower_members = {x.casefold(): x for x in cls}  # type: ignore[attr-defined]
            return cls._lower_members.get(value.casefold(), None)  # type: ignore[attr-defined]


logger = logging.getLogger(__name__)


_KT = TypeVar("_KT")
_VT = TypeVar("_VT")


class DefaultDict(dict[_KT, _VT]):
    def __init__(self, *args, default: Callable[[_KT], _VT | _KT] | None = None, **kwargs) -> None:  # type: ignore[no-untyped-def]
        super().__init__(*args, **kwargs)
        self.default = default

    def __missing__(self, key: _KT) -> _VT | _KT:
        if self.default is None:
            return key
        return self.default(key)


class Parser(StrEnum):
    ORIGINAL = auto()
    COMPLICATED = auto()
    COMICFN2DICT = auto()


def _custom_keygen() -> Callable[[Any], Any]:
    import natsort

    # Building the natsort key function is far more expensive than using it,
    # so make it once per sort instead of once per item.
    os_key = natsort.os_sort_keygen()

    def key(tup: Any) -> Any:
        lst = []
        for x in os_key(tup):
            ret = x
            if (
                isinstance(x, Sequence)
                and len(x) > 1
                and isinstance(x[1], int)
                and isinstance(x[0], str)
                and x[0] == ""
            ):
                ret = ("a", *x[1:])

            lst.append(ret)
        return tuple(lst)

    return key


def _custom_key(tup: Any) -> Any:
    return _custom_keygen()(tup)


T = TypeVar("T")


@lru_cache(maxsize=4)
def _os_sort_key(collate_locale: str | None) -> Callable[[Any], Any]:
    """The sort key for the current collation locale; making one is slow, so keep it."""
    import natsort

    if icu_available or platform.system() == "Windows":
        return natsort.os_sort_keygen()
    return _custom_keygen()


def os_sorted(lst: Iterable[T]) -> list[T]:
    try:
        collate_locale: str | None = locale.setlocale(locale.LC_COLLATE)
    except locale.Error:
        collate_locale = None
    key = _os_sort_key(collate_locale)
    lexical_sorted = sorted(lst, key=lambda item: cast(Any, item))
    return sorted(lexical_sorted, key=key)


KNOWN_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"}


@cache
def _pillow_image_extensions() -> frozenset[str]:
    try:
        from PIL import Image

        Image.init()
        return frozenset(ext for ext, format_name in Image.EXTENSION.items() if format_name in Image.OPEN)
    except Exception:
        logger.exception("Failed to load Pillow image formats")
        return frozenset()


def parse_filename(
    filename: str,
    parser: Parser = Parser.ORIGINAL,
    remove_c2c: bool = False,
    remove_fcbd: bool = False,
    remove_publisher: bool = False,
    split_words: bool = False,
    allow_issue_start_with_letter: bool = False,
    protofolius_issue_number_scheme: bool = False,
    *,
    publisher_names: Iterable[str] = (),
) -> filenameparser.FilenameInfo:
    fni = filenameparser.FilenameInfo(
        alternate="",
        annual=False,
        archive="",
        c2c=False,
        fcbd=False,
        format="",
        issue="",
        issue_count="",
        publisher="",
        remainder="",
        series="",
        title="",
        volume="",
        volume_count="",
        year="",
    )
    if not filename:
        return fni
    # macOS can hand out names with accents as separate characters, which the parsers would split words at
    filename = unicodedata.normalize("NFC", filename)

    library_info = filenameparser.parse_library_name(filename)
    if library_info is not None:
        return library_info

    filename = filenameparser.tidy_filename(filename)

    if split_words:
        import wordninja

        filename, ext = os.path.splitext(filename)
        filename = " ".join(wordninja.split(filename)) + ext

    if parser == Parser.COMPLICATED:
        lex = filenamelexer.Lex(filename, allow_issue_start_with_letter, publisher_names)
        p = filenameparser.Parse(
            lex.items,
            remove_c2c=remove_c2c,
            remove_fcbd=remove_fcbd,
            remove_publisher=remove_publisher,
            protofolius_issue_number_scheme=protofolius_issue_number_scheme,
        )
        if p.error:
            logger.info("Issue parsing filename: '%s': %s ", filename, p.error.val)
        fni = p.filename_info
    elif parser == Parser.COMICFN2DICT:
        fn2d = comicfn2dict(filename)
        fni = filenameparser.FilenameInfo(
            alternate="",
            annual=False,
            archive=fn2d.get("ext", ""),
            c2c=False,
            fcbd=False,
            issue=fn2d.get("issue", ""),
            issue_count=fn2d.get("issue_count", ""),
            publisher=fn2d.get("publisher", ""),
            remainder=fn2d.get("scan_info", ""),
            series=fn2d.get("series", ""),
            title=fn2d.get("title", ""),
            volume=fn2d.get("volume", ""),
            volume_count=fn2d.get("volume_count", ""),
            year=fn2d.get("year", ""),
            format=fn2d.get("original_format", ""),
        )
    else:
        fnp = filenameparser.FileNameParser()
        fnp.parse_filename(filename)
        fni = filenameparser.FilenameInfo(
            alternate="",
            annual=False,
            archive="",
            c2c=False,
            fcbd=False,
            issue=fnp.issue,
            issue_count=fnp.issue_count,
            publisher="",
            remainder=fnp.remainder,
            series=fnp.series,
            title="",
            volume=fnp.volume,
            volume_count="",
            year=fnp.year,
            format="",
        )
    return fni


def norm_fold(string: str) -> str:
    """Normalise and casefold string"""
    return unicodedata.normalize("NFKD", string).casefold()


def combine_notes(existing_notes: str | None, new_notes: str | None, split: str) -> str:
    split_notes, split_str, untouched_notes = (existing_notes or "").rpartition(split)
    if split_notes or split_str:
        return (split_notes + (new_notes or "")).strip()
    else:
        return (untouched_notes + "\n" + (new_notes or "")).strip()


def parse_date_str(date_str: str | None) -> tuple[int | None, int | None, int | None]:
    day = None
    month = None
    year = None
    if date_str:
        parts = date_str.split("-")
        year = xlate_int(parts[0])
        if len(parts) > 1:
            month = xlate_int(parts[1])
            if len(parts) > 2:
                day = xlate_int(parts[2])
    return day, month, year


def shorten_path(path: pathlib.Path, path2: pathlib.Path | None = None) -> tuple[pathlib.Path, pathlib.Path]:
    if path2:
        path2 = path2.absolute()

    path = path.absolute()
    shortened_path: pathlib.Path = path
    relative_path = pathlib.Path(path.anchor)

    if path.is_relative_to(path.home()):
        relative_path = path.home()
        shortened_path = path.relative_to(path.home())
    if path.is_relative_to(path.cwd()):
        relative_path = path.cwd()
        shortened_path = path.relative_to(path.cwd())

    if path2 and shortened_path.is_relative_to(path2.parent):
        relative_path = path2
        shortened_path = shortened_path.relative_to(path2)

    return relative_path, shortened_path


def path_to_short_str(original_path: pathlib.Path, renamed_path: pathlib.Path | None = None) -> str:
    rel, _original_path = shorten_path(original_path)
    path_str = str(_original_path)
    if rel.samefile(rel.cwd()):
        path_str = f"./{_original_path}"
    elif rel.samefile(rel.home()):
        path_str = f"~/{_original_path}"

    if renamed_path:
        rel, path = shorten_path(renamed_path, original_path.parent)
        rename_str = f" -> {path}"
        if rel.samefile(rel.cwd()):
            rename_str = f" -> ./{_original_path}"
        elif rel.samefile(rel.home()):
            rename_str = f" -> ~/{_original_path}"
        path_str += rename_str

    return path_str


def path_size(path: pathlib.Path | str) -> int:
    """Size in bytes of a file, or the total of the files under a folder."""
    path = pathlib.Path(path)
    if path.is_dir():
        total = 0
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        return total
    return path.stat().st_size


def format_file_size(size: int) -> str:
    """Human-readable size in decimal units, matching what macOS Finder shows."""
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            break
        value /= 1000
    if unit == "bytes":
        return f"{size} bytes" if size != 1 else "1 byte"
    return f"{value:.0f} {unit}" if value >= 100 else f"{value:.1f} {unit}"


def get_page_name_list(files: list[str]) -> list[str]:
    extensions = KNOWN_IMAGE_EXTENSIONS | _pillow_image_extensions()
    return os_sorted(
        name
        for name in files
        if os.path.splitext(name)[1].casefold() in extensions and not os.path.basename(name).startswith(".")
    )


def get_recursive_filelist(pathlist: list[str]) -> list[str]:
    """Get a recursive list of of all files under all path items in the list"""

    filelist: list[str] = []
    for p in pathlist:
        if os.path.isdir(p):
            # Sorted, so folders are read (and their first comic opened) in a predictable order.
            for root, dirs, files in os.walk(p):
                dirs.sort()
                for f in sorted(files):
                    filelist.append(os.path.join(root, f))
        elif os.path.exists(p):
            filelist.append(p)

    return filelist


# macOS marks files whose contents are still in the cloud (iCloud, Dropbox, OneDrive and other File Providers) with this st_flags bit.
# Listing or stat-ing them is instant; reading them makes macOS download the whole file first.
SF_DATALESS = 0x40000000


def is_cloud_placeholder(path: str | pathlib.Path) -> bool:
    """True when a file's contents haven't been downloaded from the cloud yet (macOS "Optimize Storage")."""
    try:
        flags = getattr(os.stat(path), "st_flags", 0)
    except OSError:
        return False
    return bool(flags & SF_DATALESS)


def add_to_path(dirname: str) -> None:
    if dirname:
        dirname = os.path.abspath(dirname)
        paths = [os.path.normpath(x) for x in split(os.environ["PATH"], os.pathsep)]

        if dirname not in paths:
            paths.insert(0, dirname)
            os.environ["PATH"] = os.pathsep.join(paths)


def remove_from_path(dirname: str) -> None:
    if dirname:
        dirname = os.path.abspath(dirname)
        paths = [os.path.normpath(x) for x in split(os.environ["PATH"], os.pathsep) if dirname != os.path.normpath(x)]

        os.environ["PATH"] = os.pathsep.join(paths)


def xlate_int(data: Any) -> int | None:
    data = xlate_float(data)
    if data is None:
        return None
    return int(data)


def xlate_float(data: Any) -> float | None:
    if isinstance(data, str):
        data = data.strip()
    if data is None or data == "":
        return None
    i: str | int | float
    if isinstance(data, (int, float)):
        i = data
    else:
        i = str(data).translate(
            DefaultDict(zip((ord(c) for c in "1234567890."), "1234567890."), default=lambda x: None)
        )
    if i == "":
        return None
    try:
        return float(i)
    except ValueError:
        return None


def xlate(data: Any) -> str | None:
    if data is None or isinstance(data, str) and data.strip() == "":
        return None

    return str(data).strip()


def split(s: str | None, c: str) -> list[str]:
    s = xlate(s)
    if s:
        return [x.strip() for x in s.strip().split(c) if x.strip()]
    return []


def split_urls(s: str | None) -> list[Url]:
    if s is None:
        return []
    # Find occurences of ' http'
    if s.count("http") > 1 and s.count(" http") >= 1:
        urls = []
        # Split urls out
        url_strings = split(s, " http")
        # Return the scheme 'http' and parse the url
        for i, url_string in enumerate(url_strings):
            if not url_string.startswith("http"):
                url_string = "http" + url_string
            urls.append(parse_url(url_string))
        return urls
    else:
        return [parse_url(s)]


def remove_articles(text: str) -> str:
    text = text.casefold()
    articles = [
        "&",
        "a",
        "am",
        "an",
        "and",
        "as",
        "at",
        "be",
        "but",
        "by",
        "for",
        "if",
        "is",
        "issue",
        "it",
        "it's",
        "its",
        "itself",
        "of",
        "or",
        "so",
        "the",
        "the",
        "with",
    ]
    new_text = ""
    for word in text.split():
        if word not in articles:
            new_text += word + " "

    new_text = new_text[:-1]

    return new_text


def sanitize_title(text: str, basic: bool = False) -> str:
    # normalize unicode and convert to ascii. Does not work for everything eg ½ to 1⁄2 not 1/2
    text = unicodedata.normalize("NFKD", text).casefold()
    # comicvine keeps apostrophes a part of the word
    text = text.replace("'", "")
    text = text.replace('"', "")
    if not basic:
        # comicvine ignores punctuation and accents
        # remove all characters that are not a letter(L), separator (Z) or number (N)
        # replace any punctuation (P) with a '-'. ComicVine search treats spaces something like an 'or' however using a dash '-' acts more like an 'and'
        # specifically this helps with titles like 'X-Men: FF'
        # makes sure that batman-superman and self-proclaimed stay separate words
        text = "".join(
            c if unicodedata.category(c)[0] not in "P" else "-" for c in text if unicodedata.category(c)[0] in "LZNP"
        )
        # remove extra space and articles and all lower case
        text = remove_articles(text).strip()

    return text


@lru_cache(maxsize=4096)
def title_key(title: str) -> str:
    """The words of a title that matter when comparing it: no case, accents, punctuation or articles."""
    return remove_articles(sanitize_title(title).replace("-", " "))


def same_title(first: str, second: str) -> bool:
    """True when two titles differ only in case, accents, punctuation, spacing or articles."""
    first, second = title_key(first), title_key(second)
    # Filenames can't hold a "/", so "Superman/Gen 13" is often written "SupermanGen 13"
    return bool(first) and first.replace(" ", "") == second.replace(" ", "")


def title_closeness(first: str, second: str) -> int:
    """How alike two titles are in percent, counting one that has all the words of the other as at least 70."""
    first, second = title_key(split_joined_words(first)), title_key(split_joined_words(second))
    if not first or not second:
        return 0
    words, other_words = set(first.split()), set(second.split())
    ratio = round(difflib.SequenceMatcher(None, first, second).ratio() * 100)
    return max(ratio, 70) if words <= other_words or other_words <= words else ratio


def split_joined_words(title: str) -> str:
    """Separate words and numbers that ran together, e.g. "SupermanGen13" to "Superman Gen 13"."""
    title = re.sub(r"(?<=[^\W\d_A-Z])(?=[A-Z](?:\.|[^\W\d_A-Z]))", " ", title)
    return re.sub(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[A-Z]{2})", " ", title)


def titles_match(search_title: str, record_title: str, threshold: int = 90) -> bool:
    if same_title(search_title, record_title):
        return True
    if _titles_similar(sanitize_title(search_title), sanitize_title(record_title), threshold):
        return True
    # Titles written with different punctuation ("Batman - Year One", "Batman: Year One") are closer as plain words
    search_key, record_key = title_key(search_title), title_key(record_title)
    return bool(search_key and record_key) and _titles_similar(search_key, record_key, threshold)


def _titles_similar(search_title: str, record_title: str, threshold: int) -> bool:
    log_msg = "search title: %s ; record title: %s ; ratio: %d ; match threshold: %d"
    thresh = threshold / 100

    s = difflib.SequenceMatcher(None, search_title, record_title)

    ratio = s.real_quick_ratio()
    if ratio < thresh:
        logger.debug(log_msg, search_title, record_title, ratio * 100, threshold)
        return False

    ratio = s.quick_ratio()
    if ratio < thresh:
        logger.debug(log_msg, search_title, record_title, ratio * 100, threshold)
        return False

    ratio = s.ratio()
    if ratio < thresh:
        logger.debug(log_msg, search_title, record_title, ratio * 100, threshold)
        return False

    logger.debug(log_msg, search_title, record_title, ratio * 100, threshold)
    return True


def file_name_candidates(file_name: pathlib.Path) -> Iterator[pathlib.Path]:
    yield file_name
    for counter in count(1):
        yield file_name.with_stem(f"{file_name.stem} ({counter})")


def unique_file(file_name: pathlib.Path) -> pathlib.Path:
    return next(candidate for candidate in file_name_candidates(file_name) if not candidate.exists())


def parse_version(s: str) -> tuple[int, int, int]:
    str_parts = s.split(".")[:3]
    parts = [int(x) if x.isdigit() else 0 for x in str_parts]
    parts.extend([0] * (3 - len(parts)))  # Ensure exactly three elements in the resulting list

    return (parts[0], parts[1], parts[2])


_languages: dict[str | None, str | None] = DefaultDict(default=lambda x: None)

_countries: dict[str | None, str | None] = DefaultDict(default=lambda x: None)


def countries() -> dict[str | None, str | None]:
    if not _countries:
        import isocodes

        for alpha_2, c in isocodes.countries.by_alpha_2:
            _countries[alpha_2] = c["name"]
    return _countries.copy()


def languages() -> dict[str | None, str | None]:
    if not _languages:
        import isocodes

        for alpha_2, lng in isocodes.extended_languages._sorted_by_index(index="alpha_2"):
            _languages[alpha_2] = lng["name"]
    return _languages.copy()


def get_language_from_iso(iso: str | None) -> str | None:
    if not _languages:
        return languages()[iso]
    return _languages[iso]


def get_language_iso(string: str | None) -> str | None:
    if string is None:
        return None
    import isocodes

    # Return current string if all else fails
    lang = string.casefold()

    found = None

    for lng in isocodes.extended_languages.items:
        for x in ("alpha_2", "alpha_3", "bibliographic", "common_name", "name"):
            if x in lng and lng[x].casefold() == lang:
                found = lng
                # break
        if found:
            break

    if found:
        return found.get("alpha_2", None)
    return lang


def get_country_from_iso(iso: str | None) -> str | None:
    if not _countries:
        return countries()[iso]
    return _countries[iso]


def get_publisher(publisher: str) -> tuple[str, str]:
    imprint = ""

    for pub in publishers.values():
        imprint, publisher, ok = pub[publisher]
        if ok:
            break

    return imprint, publisher


def update_publishers(new_publishers: Mapping[str, Mapping[str, str]]) -> None:
    for publisher in new_publishers:
        if publisher in publishers:
            publishers[publisher].update(new_publishers[publisher])
        else:
            publishers[publisher] = ImprintDict(publisher, new_publishers[publisher])


class ImprintDict(dict[str, str]):
    """
    ImprintDict takes a publisher and a dict or mapping of lowercased
    imprint names to the proper imprint name. Retrieving a value from an
    ImprintDict returns a tuple of (imprint, publisher, keyExists).
    if the key does not exist the key is returned as the publisher unchanged
    """

    def __init__(self, publisher: str, mapping: Mapping[str, str] | None = None, **kwargs) -> None:  # type: ignore[no-untyped-def]
        super().__init__(mapping if mapping is not None else {}, **kwargs)
        self.publisher = publisher

    def __missing__(self, key: str) -> None:
        return None

    def __getitem__(self, k: str) -> tuple[str, str, bool]:  # type: ignore[override]
        item = super().__getitem__(k.casefold())
        if k.casefold() == self.publisher.casefold():
            return "", self.publisher, True
        if item is None:
            return "", k, False
        else:
            return item, self.publisher, True

    def copy(self) -> ImprintDict:
        return ImprintDict(self.publisher, super().copy())


publishers: dict[str, ImprintDict] = {}


def load_publishers() -> None:
    try:
        update_publishers(json.loads((comicapi.data.data_path / "publishers.json").read_text("utf-8")))
    except Exception:
        logger.exception("Failed to load publishers.json; The are no publishers or imprints loaded")


__all__ = (
    "load_publishers",
    "file_digest",
    "Parser",
    "ImprintDict",
    "os_sorted",
    "parse_filename",
    "norm_fold",
    "combine_notes",
    "parse_date_str",
    "shorten_path",
    "path_to_short_str",
    "get_page_name_list",
    "get_recursive_filelist",
    "add_to_path",
    "remove_from_path",
    "xlate_int",
    "xlate_float",
    "xlate",
    "split",
    "split_urls",
    "remove_articles",
    "sanitize_title",
    "title_key",
    "same_title",
    "title_closeness",
    "split_joined_words",
    "titles_match",
    "unique_file",
    "parse_version",
    "countries",
    "languages",
    "get_language_from_iso",
    "get_language_iso",
    "get_country_from_iso",
    "get_publisher",
    "update_publishers",
    "load_publishers",
)
