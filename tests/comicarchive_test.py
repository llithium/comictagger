from __future__ import annotations

import errno
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import zipfile
from importlib.metadata import entry_points

import pytest

import comicapi.archivers.rar
import comicapi.archivers.zip
import comicapi.comicarchive
import comicapi.genericmetadata
from comicapi.archivers import archiver as archive_operations
from comicapi.archivers.folder import FolderArchiver
from comicapi.archivers.sevenzip import SevenZipArchiver
from comictaggerlib.cli import CLI
from comictaggerlib.resulttypes import Status
from testing.filenames import datadir


@pytest.mark.skipif(not comicapi.archivers.rar.rar_support, reason="rar support")
def test_getPageNameList():
    c = comicapi.comicarchive.ComicArchive(pathlib.Path(str(datadir)) / "fake_cbr.cbr")
    assert c.seems_to_be_a_comic_archive()
    pageNameList = c.get_page_name_list()

    assert pageNameList == [
        "!cover.jpg",  # Depending on locale punctuation or numbers might come first (Linux)
        "00.jpg",
        "page0.jpg",
        "Page1.jpeg",
        "Page2.png",
        "Page3.gif",
        "page4.webp",
        "page10.jpg",
    ]


def test_page_type_read(cbz):
    md = cbz.read_tags("cr")

    assert md.pages[0].type == comicapi.genericmetadata.PageType.FrontCover


def test_read_tags(cbz, md_saved):
    md = cbz.read_tags("cr")
    assert md == md_saved


def test_preloaded_tags_include_page_names_and_are_safe_to_edit(tmp_comic):
    expected = tmp_comic.read_tags("cr")
    tmp_comic.load_cache(["cr"])

    editable = tmp_comic.read_tags("cr")
    assert [page.filename for page in editable.pages] == [page.filename for page in expected.pages]
    editable.pages[0].filename = "changed.jpg"
    editable.series = "Changed in memory"

    reread = tmp_comic.read_tags("cr")
    assert reread.pages[0].filename == expected.pages[0].filename
    assert reread.series == expected.series


def test_failed_zip_export_preserves_destination(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "001.jpg").write_bytes(b"page one")
    (source / "002.jpg").write_bytes(b"page two")
    archiver = FolderArchiver.open(source)
    archive = comicapi.comicarchive.ComicArchive(archiver)
    read_file = archiver.read_file
    monkeypatch.setattr(archiver, "get_filename_list", lambda: ["001.jpg", "002.jpg"])

    def fail_second_page(name):
        if name == "002.jpg":
            raise OSError("unreadable page")
        return read_file(name)

    monkeypatch.setattr(archiver, "read_file", fail_second_page)
    destination = tmp_path / "export.cbz"
    destination.write_bytes(b"previous export")

    assert not archive.export_as_zip(destination)
    assert destination.read_bytes() == b"previous export"
    assert set(tmp_path.iterdir()) == {source, destination}


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS ACL syntax")
def test_zip_replacement_preserves_the_destination_acl(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "001.jpg").write_bytes(b"replacement page")
    destination = tmp_path / "existing.cbz"
    destination.write_bytes(b"old archive")
    subprocess.run(["chmod", "+a", "user:nobody deny read", str(destination)], check=True)
    acl_before = subprocess.check_output(["ls", "-le", str(destination)], text=True).splitlines()[1:]
    assert any("deny read" in entry for entry in acl_before)

    archive = comicapi.archivers.zip.ZipArchiver.open(destination)
    assert archive.copy_from_archive(FolderArchiver.open(source))

    acl_after = subprocess.check_output(["ls", "-le", str(destination)], text=True).splitlines()[1:]
    assert acl_after == acl_before
    assert archive.read_file("001.jpg") == b"replacement page"


@pytest.mark.parametrize("extension", [".cbz", ".cb7"])
@pytest.mark.parametrize("target_exists", [True, False], ids=["existing-target", "missing-target"])
def test_archive_copy_overwrites_through_a_relative_symlink(tmp_path, extension, target_exists):
    if extension == ".cb7":
        pytest.importorskip("py7zr")
        archiver = SevenZipArchiver
    else:
        archiver = comicapi.archivers.zip.ZipArchiver

    source = tmp_path / "source"
    source.mkdir()
    (source / "001.jpg").write_bytes(b"replacement page")
    relative_target = pathlib.Path("library") / f"existing{extension}"
    target = tmp_path / relative_target
    target.parent.mkdir()
    if target_exists:
        target.write_bytes(b"old archive")
    link = tmp_path / f"linked{extension}"
    try:
        link.symlink_to(relative_target)
    except OSError:
        if os.name == "nt":
            pytest.skip("creating symlinks requires Windows Developer Mode or elevated permissions")
        raise

    assert archiver.open(link).copy_from_archive(FolderArchiver.open(source))

    assert link.readlink() == relative_target
    assert archiver.open(target).read_file("001.jpg") == b"replacement page"


def test_failed_seven_zip_replacement_preserves_original_archive(cbz, tmp_path, monkeypatch):
    py7zr = pytest.importorskip("py7zr")
    path = tmp_path / "archive.cb7"
    archive = SevenZipArchiver.open(path)
    assert archive.copy_from_archive(cbz.archiver)
    original = path.read_bytes()

    def fail_write(*args, **kwargs):
        raise OSError("cannot write replacement member")

    monkeypatch.setattr(py7zr.SevenZipFile, "writestr", fail_write)
    assert not archive.write_file("ComicInfo.xml", b"<ComicInfo/>")

    assert path.read_bytes() == original
    assert set(tmp_path.iterdir()) == {path}


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode")
@pytest.mark.parametrize("remove", [False, True], ids=["replace-tag", "remove-tag"])
def test_seven_zip_rewrite_preserves_private_mode(tmp_path, remove):
    py7zr = pytest.importorskip("py7zr")
    path = tmp_path / "private.cb7"
    with py7zr.SevenZipFile(path, "w") as output:
        output.writestr(b"page", "001.jpg")
        output.writestr(b"<ComicInfo/>", "ComicInfo.xml")
    archive = SevenZipArchiver.open(path)
    path.chmod(0o600)

    old_umask = os.umask(0o022)
    try:
        if remove:
            assert archive.remove_file("ComicInfo.xml")
            assert "ComicInfo.xml" not in archive.get_filename_list()
        else:
            content = b"<ComicInfo><Title>Updated</Title></ComicInfo>"
            assert archive.write_file("ComicInfo.xml", content)
            assert archive.read_file("ComicInfo.xml") == content
    finally:
        os.umask(old_umask)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert archive.read_file("001.jpg") == b"page"


@pytest.mark.skipif(
    os.name == "nt" or not (comicapi.archivers.rar.rar_support and shutil.which("rar")),
    reason="requires POSIX permissions and the RAR executable",
)
def test_rar_replacement_preserves_private_mode(tmp_path):
    source_path = tmp_path / "source"
    source_path.mkdir()
    page = source_path / "001.jpg"
    page.write_bytes(b"old page")
    source = FolderArchiver.open(source_path)
    destination = tmp_path / "private.cbr"
    archive = comicapi.archivers.rar.RarArchiver.open(destination)
    assert archive.copy_from_archive(source)
    destination.chmod(0o600)
    page.write_bytes(b"new page")

    old_umask = os.umask(0o022)
    try:
        assert archive.copy_from_archive(source)
    finally:
        os.umask(old_umask)

    assert archive.read_file("001.jpg") == b"new page"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_failed_rar_replacement_keeps_the_original_archive(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "001.jpg").write_bytes(b"page")
    destination = tmp_path / "original.rar"
    destination.write_bytes(b"original archive")
    archive = comicapi.archivers.rar.RarArchiver.open(destination)

    def fail_rar(command, *, check=False, **kwargs):
        pathlib.Path(command[-2]).write_bytes(b"partial archive")
        result = subprocess.CompletedProcess(command, 1, stderr="RAR failed")
        if check:
            result.check_returncode()
        return result

    monkeypatch.setattr(subprocess, "run", fail_rar)

    assert not archive.copy_from_archive(FolderArchiver.open(source))
    assert destination.read_bytes() == b"original archive"
    assert set(tmp_path.iterdir()) == {source, destination}


def unsupported_publication(*args):
    raise OSError(errno.EOPNOTSUPP, "exclusive file publication is not supported")


@pytest.mark.parametrize("allow_folder", [False, True])
def test_zip_export_does_not_replace_a_destination_created_during_copy(tmp_path, monkeypatch, allow_folder):
    source = tmp_path / "source"
    source.mkdir()
    (source / "001.jpg").write_bytes(b"page")
    archiver = FolderArchiver.open(source)
    archive = comicapi.comicarchive.ComicArchive(archiver)
    destination = tmp_path / "export.cbz"
    read_file = archiver.read_file

    def create_destination_during_read(name):
        destination.write_bytes(b"another export")
        return read_file(name)

    monkeypatch.setattr(archiver, "read_file", create_destination_during_read)

    if allow_folder:
        monkeypatch.setattr(os, "link", unsupported_publication)
        monkeypatch.setattr(archive_operations, "_rename_exclusive", unsupported_publication)
        with pytest.raises(archive_operations.ArchiveExportCollision):
            archive.export_as_new_zip(destination)
    else:
        assert not archive.export_as_zip(destination, overwrite=False)
    assert destination.read_bytes() == b"another export"
    assert set(tmp_path.iterdir()) == {source, destination}


@pytest.mark.skipif(sys.platform not in ("darwin", "linux", "win32"), reason="requires a native exclusive rename")
def test_zip_export_when_hard_links_are_unsupported(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "001.jpg").write_bytes(b"page")
    archive = comicapi.comicarchive.ComicArchive(FolderArchiver.open(source))
    destination = tmp_path / "export.cbz"

    monkeypatch.setattr(os, "link", unsupported_publication)

    assert archive.export_as_zip(destination, overwrite=False)
    with zipfile.ZipFile(destination) as exported:
        assert exported.read("001.jpg") == b"page"
    assert set(tmp_path.iterdir()) == {source, destination}


@pytest.mark.parametrize("folder_fallback", [False, True], ids=["file", "folder"])
def test_unique_export_retries_a_late_collision_without_reading_the_source_again(
    tmp_path, monkeypatch, folder_fallback, config
):
    source = tmp_path / "export"
    source.mkdir()
    (source / "001.jpg").write_bytes(b"page")
    archiver = FolderArchiver.open(source)
    archive = comicapi.comicarchive.ComicArchive(archiver)
    destination = tmp_path / "export.cbz"
    destination.write_bytes(b"first export")
    late_destination = tmp_path / "export (1).cbz"
    read_file = archiver.read_file
    reads = []

    def create_destination_during_read(name):
        reads.append(name)
        late_destination.write_bytes(b"concurrent export")
        return read_file(name)

    monkeypatch.setattr(archiver, "read_file", create_destination_during_read)
    if folder_fallback:
        if os.name == "nt":
            pytest.skip("Windows uses an exclusive rename directly")
        monkeypatch.setattr(os, "link", unsupported_publication)
        monkeypatch.setattr(archive_operations, "_rename_exclusive", unsupported_publication)

    result = CLI(config.values, {}).export(archive)

    assert result.status == Status.success
    published = result.renamed_path
    assert published is not None
    assert published.name == "export (2).cbz"
    assert (published.parent.parent if folder_fallback else published.parent) == tmp_path
    with zipfile.ZipFile(published) as exported:
        assert exported.read("001.jpg") == b"page"
    assert destination.read_bytes() == b"first export"
    assert late_destination.read_bytes() == b"concurrent export"
    assert reads == ["001.jpg"]


@pytest.mark.skipif(os.name == "nt", reason="Windows uses an exclusive rename directly")
def test_zip_export_uses_a_sibling_folder_if_neither_exclusive_operation_is_available(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "001.jpg").write_bytes(b"page")
    archive = comicapi.comicarchive.ComicArchive(FolderArchiver.open(source))
    destination = tmp_path / "export.cbz"
    monkeypatch.setattr(os, "link", unsupported_publication)
    monkeypatch.setattr(archive_operations, "_rename_exclusive", unsupported_publication)

    assert not archive.export_as_zip(destination, overwrite=False)
    assert set(tmp_path.iterdir()) == {source}

    old_umask = os.umask(0o027)
    try:
        exported_path = archive.export_as_new_zip(destination)
    finally:
        os.umask(old_umask)
    assert exported_path is not None
    assert exported_path.name == destination.name
    assert exported_path.parent.parent == destination.parent
    assert stat.S_IMODE(exported_path.parent.stat().st_mode) == 0o750
    with zipfile.ZipFile(exported_path) as exported:
        assert exported.read("001.jpg") == b"page"
    assert set(tmp_path.iterdir()) == {source, exported_path.parent}


def test_write_cr(tmp_comic):
    md = tmp_comic.read_tags("cr")
    md.apply_default_page_list(tmp_comic.get_page_name_list())
    md.series = "Persisted series"

    assert tmp_comic.write_tags(md, "cr")

    persisted_md = comicapi.comicarchive.ComicArchive(tmp_comic.path).read_tags("cr")
    assert persisted_md.series == "Persisted series"


@pytest.mark.skipif(not (comicapi.archivers.rar.rar_support and shutil.which("rar")), reason="rar support")
def test_save_cr_rar(tmp_path, md_saved, md):
    cbr_path = datadir / "fake_cbr.cbr"
    shutil.copy(cbr_path, tmp_path)

    tmp_comic = comicapi.comicarchive.ComicArchive(tmp_path / cbr_path.name)
    assert tmp_comic.seems_to_be_a_comic_archive()
    assert tmp_comic.write_tags(md, "cr")

    new_md = tmp_comic.read_tags("cr")

    # This is a fake CBR we don't need to care about the pages for this test
    new_md.pages = []
    md_saved.pages = []
    assert new_md == md_saved


def test_page_type_write(tmp_comic):
    md = tmp_comic.read_tags("cr")
    t = md.pages[1]
    t.type = comicapi.genericmetadata.PageType.BackCover

    assert tmp_comic.write_tags(md, "cr")

    persisted_md = comicapi.comicarchive.ComicArchive(tmp_comic.path).read_tags("cr")
    assert persisted_md.pages[1].type == comicapi.genericmetadata.PageType.BackCover


def test_invalid_zip(tmp_comic: comicapi.comicarchive.ComicArchive, md):
    with open(tmp_comic.path, mode="b+r") as f:
        # Corrupting the first file only breaks the first file. If it is never read then no exception will be raised
        f.seek(-10, os.SEEK_END)  # seek to a probably bad place in th Central Directory and write some bytes
        f.write(b"PK\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000")

    result = tmp_comic.write_tags(md, "cr")  # This is not the first file
    assert result
    assert not tmp_comic.seems_to_be_a_comic_archive()  # Calls archiver.is_valid


archivers = []

for x in entry_points(group="comicapi.archiver"):
    archiver = x.load()
    supported = archiver.enabled
    exe_found = True
    if archiver.exe != "":
        exe_found = bool(shutil.which(archiver.exe))
    archivers.append(
        pytest.param(archiver, marks=pytest.mark.skipif(not (supported and exe_found), reason="archiver not enabled"))
    )


@pytest.mark.parametrize("archiver", archivers)
def test_copy_from_archive(archiver, tmp_path, cbz, md_saved):
    comic_path = tmp_path / cbz.path.with_suffix("").name

    archive = archiver.open(comic_path)

    assert archive.copy_from_archive(cbz.archiver)

    comic_archive = comicapi.comicarchive.ComicArchive(comic_path)

    assert comic_archive.seems_to_be_a_comic_archive()
    assert set(cbz.archiver.get_filename_list()) == set(comic_archive.archiver.get_filename_list())

    md = comic_archive.read_tags("cr")
    assert md == md_saved


def test_rename(tmp_comic, tmp_path):
    old_path = tmp_comic.path
    tmp_comic.rename(tmp_path / "test.cbz")
    assert not old_path.exists()
    assert tmp_comic.path.exists()
    assert tmp_comic.path != old_path


def test_rename_removes_an_empty_source_directory(tmp_comic, tmp_path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source_path = source_dir / tmp_comic.path.name
    tmp_comic.rename(source_path)

    tmp_comic.rename(tmp_path / "library" / "renamed.cbz", remove_empty_source_dir=True)

    assert not source_dir.exists()


def test_rename_keeps_a_nonempty_source_directory(tmp_comic, tmp_path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source_path = source_dir / tmp_comic.path.name
    tmp_comic.rename(source_path)
    (source_dir / "keep.txt").touch()

    tmp_comic.rename(tmp_path / "library" / "renamed.cbz", remove_empty_source_dir=True)

    assert source_dir.exists()


@pytest.mark.skipif(not comicapi.archivers.rar.rar_support, reason="rar support")
def test_rename_reopens_cached_rar_archive(tmp_path):
    source = datadir / "fake_cbr.cbr"
    old_path = tmp_path / source.name
    new_path = tmp_path / "renamed.cbr"
    shutil.copy(source, old_path)
    archive = comicapi.comicarchive.ComicArchive(old_path)
    archive_files = archive.archiver.get_filename_list()
    expected_contents = archive.archiver.read_file(archive_files[0])

    archive.rename(new_path)

    assert archive.archiver.read_file(archive_files[0]) == expected_contents


def test_rename_failure_preserves_original(tmp_comic, tmp_path, monkeypatch):
    old_path = tmp_comic.path

    def fail_move(*args, **kwargs):
        raise OSError("move failed")

    monkeypatch.setattr(shutil, "move", fail_move)
    with pytest.raises(OSError, match="move failed"):
        tmp_comic.rename(tmp_path / "test.cbz")

    assert old_path.exists()
    assert tmp_comic.path == old_path
    assert tmp_comic.archiver.path == old_path


def test_page_scan_shares_reader_and_releases_it(tmp_comic, monkeypatch):
    from unittest.mock import Mock

    from comicapi.archivers.archiver import read_archive

    tmp_comic.get_page_name_list()
    md = comicapi.genericmetadata.GenericMetadata()
    factory = Mock(wraps=comicapi.archivers.zip.ZipFile)
    monkeypatch.setattr(comicapi.archivers.zip, "ZipFile", factory)
    tmp_comic.apply_archive_info_to_metadata(md, True, True)

    assert factory.call_count == 1
    assert all(p.width and p.height and p.byte_size for p in md.pages)
    # A later session must see writes made after the first reader was closed.
    assert tmp_comic.archiver.write_file("new.txt", b"new contents")
    with read_archive(tmp_comic.archiver) as read:
        assert read("new.txt") == b"new contents"


def test_bulk_delete_preserves_remaining_contents_and_comment(tmp_comic, monkeypatch):
    from unittest.mock import Mock

    original = {name: tmp_comic.archiver.read_file(name) for name in tmp_comic.archiver.get_filename_list()}
    names = tmp_comic.get_page_name_list().copy()
    assert len(names) >= 2
    tmp_comic.archiver.set_comment("Preserved comment")
    repacks = Mock()
    original_repack = comicapi.archivers.zip.ZipFile.repack

    def repack(archive, removed):
        repacks()
        return original_repack(archive, removed)

    monkeypatch.setattr(comicapi.archivers.zip.ZipFile, "repack", repack)
    assert tmp_comic.remove_pages([0, 1, 1, -1, 99999]) == [0, 1]
    assert repacks.call_count == 1
    assert tmp_comic.get_page_name_list() == names[2:]
    assert tmp_comic.archiver.get_comment() == "Preserved comment"
    remaining = {name: tmp_comic.archiver.read_file(name) for name in tmp_comic.archiver.get_filename_list()}
    assert remaining == {name: data for name, data in original.items() if name not in names[:2]}


def test_legacy_archiver_bulk_fallback_and_partial_failure(tmp_comic):
    from comicapi.archivers.archiver import read_archive

    underlying = tmp_comic.archiver
    names = tmp_comic.get_page_name_list().copy()

    class LegacyArchiver:
        def read_file(self, name):
            return underlying.read_file(name)

        def remove_file(self, name):
            return name != names[0] and underlying.remove_file(name)

    tmp_comic.archiver = LegacyArchiver()
    with read_archive(tmp_comic.archiver) as read:
        assert read(names[0]) == underlying.read_file(names[0])
    assert tmp_comic.remove_pages([0, 1]) == [1]
    assert names[0] in underlying.get_filename_list()
    assert names[1] not in underlying.get_filename_list()


def test_page_scan_continues_after_bad_image(tmp_comic):
    name = tmp_comic.get_page_name_list()[0]
    assert tmp_comic.archiver.write_file(name, b"invalid image")
    md = comicapi.genericmetadata.GenericMetadata()
    tmp_comic.apply_archive_info_to_metadata(md, True, True)
    assert md.pages[0].byte_size == len(b"invalid image")
    assert md.pages[0].width is None
    assert all(p.width and p.height for p in md.pages[1:])


def test_seven_zip_tag_write_decompresses_the_archive_once(cbz, tmp_path, monkeypatch):
    """A solid 7z must not be decompressed once per page when tags are written (it froze the UI for minutes)."""
    py7zr = pytest.importorskip("py7zr")
    path = tmp_path / "solid.cbz"  # 7z data with a .cbz name, as some releases ship
    assert SevenZipArchiver.open(path).copy_from_archive(cbz.archiver)
    archive = comicapi.comicarchive.ComicArchive(path)
    assert archive.archiver.name() == "Seven Zip"
    page_count = archive.get_number_of_pages()
    assert page_count > 1

    opened = []
    original_init = py7zr.SevenZipFile.__init__

    def counting_init(self, file, mode="r", *args, **kwargs):
        opened.append(mode)
        original_init(self, file, mode, *args, **kwargs)

    monkeypatch.setattr(py7zr.SevenZipFile, "__init__", counting_init)
    md = comicapi.genericmetadata.GenericMetadata(series="Solid", issue="1")
    assert archive.write_tags(md, "cr")

    assert opened.count("r") < page_count
    archive.reset_cache()
    written = archive.read_tags("cr")
    assert written.series == "Solid"
    assert all(page.width and page.height for page in written.pages)


def test_seven_zip_rewrite_puts_the_replacement_first(tmp_path):
    py7zr = pytest.importorskip("py7zr")
    path = tmp_path / "tagged.cb7"
    with py7zr.SevenZipFile(path, "w") as output:
        output.writestr(b"page 1", "001.jpg")
        output.writestr(b"page 2", "002.jpg")
        output.writestr(b"<ComicInfo/>", "ComicInfo.xml")

    assert SevenZipArchiver.open(path).write_file("ComicInfo.xml", b"<ComicInfo><Series>New</Series></ComicInfo>")

    with py7zr.SevenZipFile(path, "r") as archive:
        assert archive.getnames()[0] == "ComicInfo.xml"
        contents = {name: data.read() for name, data in archive.readall().items()}
    assert contents == {
        "ComicInfo.xml": b"<ComicInfo><Series>New</Series></ComicInfo>",
        "001.jpg": b"page 1",
        "002.jpg": b"page 2",
    }


def test_tag_presence_is_remembered_until_the_file_changes(tmp_comic, monkeypatch):
    tag = comicapi.comicarchive.tags["cr"]
    calls = []
    real_has_tags = type(tag).has_tags

    def counting_has_tags(self, archive):
        calls.append(archive)
        return real_has_tags(self, archive)

    monkeypatch.setattr(type(tag), "has_tags", counting_has_tags)
    assert tmp_comic.has_tags("cr") is True
    tmp_comic.reset_cache()
    calls.clear()

    present = [tmp_comic.has_tags("cr") for _ in range(5)]
    assert present == [True] * 5
    assert len(calls) == 1

    # Another program removes the tags: the next check sees the new file.
    other = comicapi.comicarchive.ComicArchive(tmp_comic.path)
    assert other.remove_tags("cr")
    stat_result = os.stat(tmp_comic.path)
    os.utime(tmp_comic.path, ns=(stat_result.st_atime_ns, stat_result.st_mtime_ns + 5_000_000_000))
    assert tmp_comic.has_tags("cr") is False
    assert tmp_comic.read_tags("cr").is_empty


def test_read_tags_are_reused_and_safe_to_edit(tmp_comic, monkeypatch):
    tmp_comic.reset_cache()
    first = tmp_comic.read_tags("cr")
    assert not first.is_empty

    def fail(*_args, **_kwargs):
        raise AssertionError("tags were read from the archive again")

    monkeypatch.setattr(type(comicapi.comicarchive.tags["cr"]), "read_tags", fail)
    first.series = "Changed by the caller"
    second = tmp_comic.read_tags("cr")
    assert second.series != "Changed by the caller"
    monkeypatch.undo()

    md = second.copy()
    md.series = "Written here"
    assert tmp_comic.write_tags(md, "cr")
    assert tmp_comic.read_tags("cr").series == "Written here"


def test_comic_check_does_not_reopen_a_zip_already_validated(tmp_comic, monkeypatch):
    archive = comicapi.comicarchive.ComicArchive(tmp_comic.path)
    calls = []
    real_is_zipfile = zipfile.is_zipfile
    monkeypatch.setattr(zipfile, "is_zipfile", lambda path: calls.append(path) or real_is_zipfile(path))

    assert archive.seems_to_be_a_comic_archive()
    assert calls == []

    archive.rename(tmp_comic.path.with_name("renamed.cbz"))
    assert archive.seems_to_be_a_comic_archive()
    assert len(calls) == 1


@pytest.mark.skipif(not comicapi.archivers.rar.rar_support, reason="rar support")
@pytest.mark.parametrize(
    "rar_works, read_only, reason",
    [
        (True, "", ""),
        (False, "", "ComicTagger needs the rar program to write to this file."),
        (True, "comic.cbr", "This file is locked (read-only) on disk."),
        (True, "folder", "The folder this file is in is read-only."),
    ],
)
def test_read_only_reason(monkeypatch, tmp_path, rar_works, read_only, reason):
    folder = tmp_path / "folder"
    folder.mkdir()
    path = folder / "comic.cbr"
    shutil.copy(datadir / "fake_cbr.cbr", path)
    monkeypatch.setattr(comicapi.archivers.rar.RarArchiver, "exe", "rar")
    monkeypatch.setattr(comicapi.archivers.rar.RarArchiver, "is_writable", lambda self: rar_works)
    monkeypatch.setattr(comicapi.comicarchive.os, "access", lambda path, mode: pathlib.Path(path).name != read_only)

    archive = comicapi.comicarchive.ComicArchive(path)

    assert archive.read_only_reason() == reason
    assert archive.is_writable() is not bool(reason)
