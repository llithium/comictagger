#!/bin/zsh
# Builds dist/ComicTagger.app.  "./build.sh install" also copies it to /Applications.
set -euo pipefail
cd "${0:a:h}"
app=dist/ComicTagger.app
installed=/Applications/ComicTagger.app
venv=.tox/build-venv

fail() { echo "$1" >&2; exit 1 }
version() { "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true }
stop_if_running() {
  if [[ "$1" == install ]] && pgrep -f "^$installed/" >/dev/null; then
    fail "ComicTagger is running. Quit it, then run ./build.sh install again."
  fi
}

[[ -z "${1:-}" || "$1" == install ]] || fail "Usage: ./build.sh [install]"
stop_if_running "${1:-}"

# PyICU is compiled against Homebrew's ICU.
command -v brew >/dev/null || fail "Homebrew is needed. Get it from https://brew.sh/"
icu=$(brew --prefix icu4c 2>/dev/null || true)
if [[ ! -d "$icu/lib/pkgconfig" ]] || ! command -v pkg-config >/dev/null; then
  fail "ICU or pkg-config is missing. Run: brew install icu4c pkg-config"
fi
export PKG_CONFIG_PATH="$icu/lib/pkgconfig" PATH="$icu/bin:$icu/sbin:$PATH"

# Use $PYTHON if it's set. Otherwise use the default Python if it's new enough,
# or else the newest one that is.
candidates=(python3 python3.{15,14,13,12,11,10})
if [[ -n "${PYTHON:-}" ]]; then candidates=($PYTHON); fi
python=
for candidate in $candidates; do
  if [[ "$(version $candidate)" == 3.(10|11|12|13|14|15) ]]; then python=$candidate; break; fi
done
if [[ -z "$python" && -n "${PYTHON:-}" ]]; then
  fail "$PYTHON isn't installed, or isn't Python 3.10 to 3.15."
fi
[[ -n "$python" ]] || fail "Python 3.10 to 3.15 is needed. Run: brew install python"

# Start over when the last build used another Python.
if [[ "$(version $venv/bin/python)" != "$(version $python)" ]]; then
  rm -rf .tox
  $python -m venv $venv
fi
$venv/bin/python -m pip install --quiet --disable-pip-version-check --upgrade tox
$venv/bin/python -m tox run -e clean,pyinstaller
codesign --verify --deep --strict $app
echo "Built $PWD/$app"

if [[ "${1:-}" == install ]]; then
  stop_if_running install
  rm -rf "$installed.new"
  ditto "$app" "$installed.new"
  rm -rf "$installed"
  mv "$installed.new" "$installed"
  echo "Installed $installed"
fi
