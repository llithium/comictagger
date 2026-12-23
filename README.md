[![CI](https://github.com/llithium/comictagger/actions/workflows/build.yaml/badge.svg?branch=main&event=push)](https://github.com/llithium/comictagger/actions/workflows/build.yaml)

# ComicTagger

ComicTagger is a Python and PyQt app for writing metadata to digital comics on macOS, Windows, and Linux. This fork of [ComicTagger](https://github.com/comictagger/comictagger) adds Kapowarr-compatible renaming and improvements to archive handling, tagging, and the GUI.

![ComicTagger logo](comictaggerlib/graphics/app.png)

## Features

- Fetch comic information from [Comic Vine](https://comicvine.gamespot.com/).
- Auto-tag a whole folder by matching cover images. Each file is tagged as it's matched, and you can keep working during the run.
- Fix what auto-tag missed in one **Review** view. It sorts files into needs review, no match, errors and tagged, shows your cover next to the match, and lets you search by hand without extra windows.
- Edit tags by hand, with the open files shown as cards or a table.
- Read and write ComicRack metadata (`ComicInfo.xml`) in CBZ archives.
- Read CBR archives, with write support available through external [RAR tools](https://www.rarlab.com/download.htm).
- Rename files to match their tags, including [Kapowarr's file names](#kapowarr-compatible-renaming).
- Use the GUI or CLI for tagging, renaming, and archive operations.

The [upstream wiki](https://github.com/comictagger/comictagger/wiki) covers shared features and plugin setup. Report issues with this fork in [this repository](https://github.com/llithium/comictagger/issues).

## Kapowarr-compatible renaming

This fork can rename tagged files using Kapowarr-compatible filenames:

```text
{series_name} ({year}) Volume {volume_number} Issue {issue_number}
```

Turn on **Kapowarr naming** in the Archive Rename window, or **Use Kapowarr-compatible naming** in **Preferences → Rename**, and check the preview before you apply it.

- Names come from the comic's embedded ComicInfo metadata. The `Format` field decides the name for TPB, one-shot, hardcover, omnibus, and Volume-As-Issue comics. ComicTagger doesn't read or change a Kapowarr database.
- The year is the series' start year (`SeriesStartYear`) from Comic Vine, or the issue year if that's missing. Auto-tag older archives once to fill it in.
- Renamed files stay in their folder. To move them too, turn on **Move to Destination Directory** and set a **Destination Directory** in the preferences.
- On the command line, use `--kapowarr-naming`, plus `--move --dir /path/to/destination` to move files. It can't be combined with `--only-move`.

## Installation

### macOS app

This fork has no released downloads yet, so build the app on your Mac. It takes a minute or two and makes the same app and DMG as CI. You need an Apple Silicon Mac with [Homebrew](https://brew.sh/).

```bash
brew install python@3.13 icu4c pkg-config
export PKG_CONFIG_PATH="$(brew --prefix icu4c)/lib/pkgconfig"
export PATH="$(brew --prefix icu4c)/bin:$(brew --prefix icu4c)/sbin:$PATH"

git clone https://github.com/llithium/comictagger.git
cd comictagger
"$(brew --prefix python@3.13)/bin/python3.13" -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip tox
python -m tox r -m build
```

The app is `dist/ComicTagger.app` and the DMG is in `dist/binary/`. Drag the app to **Applications**. Its version looks like `0.1.dev1958` because this fork has no version tags.

- **Use Python 3.13 or 3.14, not 3.15.** The AVIF and JPEG XL image plugins have no 3.15 wheels, so the build fails. If plain `python3` is 3.15 on your Mac, the commands above still use 3.13.
- **To build again later,** open the `comictagger` folder, run `git pull`, the two `export` lines, `source .venv/bin/activate` and the last command.
- **If you switch Python versions,** delete `.venv` and `.tox` first.

Successful [CI runs](https://github.com/llithium/comictagger/actions/workflows/build.yaml) also attach a DMG, kept for 14 days. GitHub often has no Apple Silicon machine free and cancels the Mac job before it starts, so a recent one may not be there.

### From source

Use Python 3.10 or newer. On macOS, install ICU and pkg-config first:

```bash
brew install icu4c pkg-config
export PKG_CONFIG_PATH="$(brew --prefix icu4c)/lib/pkgconfig"
```

```bash
git clone https://github.com/llithium/comictagger.git
cd comictagger
python3 -m venv .venv
source .venv/bin/activate
python -m pip install '.[GUI]'
comictagger
```

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`.
Omit `[GUI]` for CLI use, or add optional extras such as `[GUI,CBR,7Z]` for RAR and 7z support.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, checks, and packaging. The default branch is `main`.

## Credits and license

ComicTagger is distributed under the [Apache License 2.0](LICENSE). See [AUTHORS](AUTHORS) for contributors. Bundled third-party code retains its own licenses.
