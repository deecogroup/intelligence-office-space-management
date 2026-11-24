#!/usr/bin/env bash
# Fails when a relative link in a tracked Markdown file points to a path that does not exist.
# External links (http, https, mailto) and in-page anchors are not checked.
set -euo pipefail

status=0
while IFS= read -r file; do
  dir=$(dirname "$file")
  # Capture the target of [text](target), without any #anchor or "title".
  while IFS= read -r target; do
    case "$target" in
      http://* | https://* | mailto:* | "#"* | "") continue ;;
    esac
    path="${target%%#*}"
    path="${path%% *}"
    [ -z "$path" ] && continue
    if [ ! -e "$dir/$path" ] && [ ! -e "$path" ]; then
      echo "$file: broken link -> $target"
      status=1
    fi
  done < <(grep -oE '\]\([^)]+\)' "$file" | sed -E 's/^\]\(//; s/\)$//' || true)
done < <(git ls-files '*.md')

exit $status
