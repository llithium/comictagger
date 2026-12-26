[![CI](https://github.com/llithium/comictagger/actions/workflows/build.yaml/badge.svg?branch=main&event=push)](https://github.com/llithium/comictagger/actions/workflows/build.yaml)

# ComicTagger

ComicTagger is a Python and PyQt app for writing metadata to digital comics on macOS, Windows, and Linux. This fork of [ComicTagger](https://github.com/comictagger/comictagger) adds Kapowarr-compatible renaming and improvements to archive handling, tagging, and the GUI.

![ComicTagger logo](comictaggerlib/graphics/app.png)

## Features

- Fetch comic information from [Comic Vine](https://comicvine.gamespot.com/).
- Auto-tag a whole folder by matching cover images. Each file is tagged as it's matched, and you can keep working during the run.
- Fix what auto-tag missed in one **Review** view. It sorts files into needs review, no match, errors and tagged, shows your cover next to the match, and lets you search by hand without extra windows. **Rename all** in the Tagged group renames everything that's done.
- Edit tags by hand, with the open files shown as cards or a table.
- Read and write ComicRack metadata (`ComicInfo.xml`) in CBZ archives.
- Read CBR archives, and [write tags to them](#writing-to-cbr-files) with the external `rar` tool, or convert them to CBZ as you tag them.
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

This fork has no released downloads yet, so build the app on your Mac. It takes a minute or two. You need an Apple Silicon Mac with [Homebrew](https://brew.sh/).

```bash
brew install python icu4c pkg-config
git clone https://github.com/llithium/comictagger.git
cd comictagger
./build.sh            # builds dist/ComicTagger.app
./build.sh install    # also copies it to /Applications
```

- **To update later,** run `git pull` and `./build.sh install` in the same folder. Quit ComicTagger first.
- **Folder access:** macOS may ask again for access to your folders after a rebuild.
- **Version:** a fresh clone gives one like `0.1.dev1960`, because this fork has no version tags on GitHub.
- **JPEG XL pages:** an app built with Python 3.15 can't open `.jxl` pages, because the JPEG XL add-on doesn't have a ready-made 3.15 version yet. If you need them, run `brew install python@3.14` and build with `PYTHON=python3.14 ./build.sh install`. All other image formats work.

Successful [CI runs](https://github.com/llithium/comictagger/actions/workflows/build.yaml) also attach a DMG, kept for 14 days. GitHub often has no Apple Silicon machine free and cancels the Mac job before it starts, so a recent one may not be there.

### Writing to CBR files

Reading CBR files needs nothing extra on macOS, but only RARLab's own `rar` tool can write to them.

The simplest way around that is to turn on **Convert CBR files to CBZ when saving tags** in **Preferences → General**. Saving tags or auto-tagging a CBR then makes a CBZ with the same files plus the tags, and moves the CBR to the Trash. If the CBZ can't be finished, the CBR stays as it was. On the command line, use `--convert-cbr-to-cbz`.

To keep your files as CBR you need `rar`. Homebrew [disabled its `rar` package](https://formulae.brew.sh/cask/rar) on September 1, 2026, so install the tool yourself:

1. Download RAR for macOS from [RARLab](https://www.rarlab.com/download.htm) and unpack it.
2. RARLab doesn't have Apple check the tool, so macOS blocks a downloaded copy. If you trust it, unblock it and move it into place in Terminal:

   ```bash
   cd ~/Downloads/rar
   xattr -c rar
   mv rar /opt/homebrew/bin/
   ```

3. Restart ComicTagger.

You can keep `rar` in another folder if you choose it in **Preferences → RAR Tools**. If only some CBR files are marked read-only, those files are locked on disk, and neither `rar` nor converting will change that.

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
