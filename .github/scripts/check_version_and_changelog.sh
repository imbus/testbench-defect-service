#!/usr/bin/env bash
# Warn when a pull request changes the package but not its version or changelog.
#
# Only the package's own code counts (the folder holding __version__); a
# pull request that touches only tests, docs or CI needs neither. The check
# warns, it never fails: a version is often raised in a release pull request
# of its own, and the warning is the reminder for that.
#
# Environment:
#   VERSION_FILE  the package's __init__.py
#   BASE_SHA      the commit the pull request is based on
# Needs the full history and tags (actions/checkout with fetch-depth: 0).
set -euo pipefail

package_dir=$(dirname "$VERSION_FILE")
version_of() {
  sed -n 's/^__version__ *= *["'\'']\([^"'\'']*\)["'\''].*/\1/p' | head -n 1
}

changed=$(git diff --name-only "$BASE_SHA"...HEAD)
code_changed=$(printf '%s\n' "$changed" | grep -E "^$package_dir/" | grep -vE '(^|/)tests?/' || true)

summary() { echo "$1" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"; echo "$1"; }
# warn FILE TITLE MESSAGE: an annotation on the pull request and a line in the job summary
warn() {
  echo "::warning file=$1,title=$2::$3"
  echo "**$2:** $3" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
}

if [ -z "$code_changed" ]; then
  summary "No package code changed: version and changelog need no update."
  exit 0
fi

version=$(version_of < "$VERSION_FILE")
base_version=$(git show "$BASE_SHA:$VERSION_FILE" | version_of)
# Released versions are the vX.Y.Z tags; malformed ones such as v.1.3.1 are ignored.
latest_tag=$(git tag --list 'v[0-9]*' --sort=-v:refname | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1 || true)
released=${latest_tag#v}

summary "Package code changed. Version: $base_version on the base, $version here; latest release: ${released:-none}."

newest=$(printf '%s\n%s\n' "$version" "${released:-0}" | sort -V | tail -n 1)
if [ -n "$released" ] && { [ "$version" = "$released" ] || [ "$newest" != "$version" ]; }; then
  warn "$VERSION_FILE" "Version not raised" "__version__ is $version, but $released is already released. Raise it before this change is released."
fi

if ! printf '%s\n' "$changed" | grep -qx 'CHANGELOG.md'; then
  warn CHANGELOG.md "Changelog not updated" "This pull request changes $package_dir but not CHANGELOG.md. Add an entry under Unreleased if users notice the change."
fi
