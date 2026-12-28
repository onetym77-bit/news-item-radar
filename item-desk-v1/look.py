#!/usr/bin/env python3
"""Find a word in the full minutes: python look.py minutes.jsonl.gz <word> [key]"""
import gzip
import json
import re
import sys


def find(rows, word, key=None, width=220, per_minute=3):
    for row in rows:
        if key and row["key"] != key:
            continue
        body = re.sub(r"\s+", " ", row["body"])
        for match in list(re.finditer(re.escape(word), body))[:20 if key else per_minute]:
            yield row, body[max(0, match.start() - width):match.end() + width]


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    with gzip.open(sys.argv[1], "rt", encoding="utf-8") as handle:
        for row, text in find(map(json.loads, handle), *sys.argv[2:]):
            print(f"[{row['source_name']} {row['meeting_date']} {row['key']}] …{text}…\n")
