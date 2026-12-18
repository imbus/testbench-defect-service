#!/usr/bin/env bash
# Match a published release to the package version.
#
# __version__ in the package is what the wheel and the binaries are named
# after, so it is the version of the release. When the release's tag is not
# v<version>, the release is moved to that tag (created on the released
# commit); when its title does not name the version, the title becomes
# v<version>. Everything after this step uses the corrected tag and version.
#
# The step refuses, and the release stops, when v<version> already belongs
# to another commit or to another release: then the version in the code was
# not raised, and only a person can decide what to do.
#
# Environment:
#   VERSION_FILE  the package's __init__.py
#   TAG, NAME     the release's tag and title, RELEASE_ID its id
#   REPO          owner/name, SHA the released commit, GH_TOKEN for gh
# Outputs (GITHUB_OUTPUT): version, tag
set -euo pipefail

VERSION=$(sed -n 's/^__version__ *= *["'\'']\([^"'\'']*\)["'\''].*/\1/p' "$VERSION_FILE" | head -n 1)
if [ -z "$VERSION" ]; then
  echo "::error::No __version__ found in $VERSION_FILE"
  exit 1
fi
WANT="v$VERSION"
echo "Package version: $VERSION (tag $WANT); release tag: $TAG; release title: $NAME"

if [ "$TAG" != "$WANT" ]; then
  echo "::warning title=Release tag corrected::The release was tagged '$TAG', but the package version is $VERSION. Moving the release to tag '$WANT'."

  if git fetch --quiet --no-tags origin "+refs/tags/$WANT:refs/tags/$WANT" 2>/dev/null; then
    commit=$(git rev-parse "refs/tags/$WANT^{commit}")
    if [ "$commit" != "$SHA" ]; then
      echo "::error::Tag '$WANT' already exists on commit $commit, not on the released commit $SHA. Raise __version__ in $VERSION_FILE, or delete the release and publish it with the right tag."
      exit 1
    fi
  fi
  if gh api "repos/$REPO/releases/tags/$WANT" --silent 2>/dev/null; then
    echo "::error::Another release already uses tag '$WANT'. Raise __version__ in $VERSION_FILE, or delete one of the releases."
    exit 1
  fi

  gh api --method PATCH "repos/$REPO/releases/$RELEASE_ID" \
    -f tag_name="$WANT" -f target_commitish="$SHA" --silent
  echo "Release moved to tag $WANT. The old tag '$TAG' is kept; delete it if nothing uses it."
fi

# The title must name the version as a whole, so "v.1.3.1" does not pass for 1.3.1.
escaped=${VERSION//./\\.}
if ! printf '%s' "$NAME" | grep -Eq "(^|[^0-9.])v?$escaped([^0-9.]|$)"; then
  echo "::warning title=Release title corrected::The release title '$NAME' does not name version $VERSION. Renaming it to '$WANT'."
  gh api --method PATCH "repos/$REPO/releases/$RELEASE_ID" -f name="$WANT" --silent
fi

{
  echo "version=$VERSION"
  echo "tag=$WANT"
} >> "$GITHUB_OUTPUT"
