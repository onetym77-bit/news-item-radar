#!/usr/bin/env bash
# Hand the desk folder to the judging session as an asset of one draft release.
# A draft is visible only to people with write access, is not a commit, and is
# served from a fixed GitHub host. Artifact downloads use changing blob hosts
# that the judging session cannot reach.
# Usage: deliver.sh <zip file> <asset prefix>   (needs GH_TOKEN, GITHUB_REPOSITORY)
set -euo pipefail
file="$1"; prefix="$2"; name="item-desk-inbox"; keep=7
repo="repos/$GITHUB_REPOSITORY"
find_id() {
  gh api "$repo/releases?per_page=100" --jq "[.[] | select(.draft and .name==\"$name\")][0].id // empty"
}
id="$(find_id)"
if [ -z "$id" ]; then
  id="$(gh api -X POST "$repo/releases" -f tag_name="$name" -f name="$name" -F draft=true \
    -f body="통합 아이템 데스크 자료 전달함. 게시하지 않는 초안이며 최근 ${keep}개만 둔다." --jq .id)"
fi
gh api -X POST "https://uploads.github.com/$repo/releases/$id/assets?name=$(basename "$file")" \
  -H "Content-Type: application/zip" --input "$file" --jq '"delivered \(.id) \(.name) \(.size)"'
gh api "$repo/releases/$id/assets?per_page=100" \
  --jq "[.[] | select(.name|startswith(\"$prefix\"))] | sort_by(.created_at) | reverse | .[$keep:][].id" |
while read -r old; do
  gh api -X DELETE "$repo/releases/assets/$old"
done
