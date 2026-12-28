#!/usr/bin/env bash
# Hand files to the analysis session as assets of one unpublished draft release.
# Minutes are never committed. Usage: deliver.sh <file>...  (GH_TOKEN, GITHUB_REPOSITORY)
set -euo pipefail
name="council-history-inbox"; repo="repos/$GITHUB_REPOSITORY"
id="$(gh api "$repo/releases?per_page=100" --jq "[.[] | select(.draft and .name==\"$name\")][0].id // empty")"
if [ -z "$id" ]; then
  id="$(gh api -X POST "$repo/releases" -f tag_name="$name" -f name="$name" -F draft=true \
    -f body="의회 회의록 전수조사 자료 전달함. 게시하지 않는 초안이다." --jq .id)"
fi
for file in "$@"; do
  gh api -X POST "https://uploads.github.com/$repo/releases/$id/assets?name=$(basename "$file")" \
    -H "Content-Type: application/zip" --input "$file" --jq '"delivered \(.id) \(.name) \(.size)"'
done
