#!/usr/bin/env python3
"""Check that every quoted line in a judged tip list appears in its minute.

Usage: python verify_quotes.py minutes_latest.jsonl.gz tips.json

tips.json is a list of objects with at least "key" (the minute key) and
"quote". Prints one line per tip and exits 1 if any quote is not found, so a
judging session can drop or fix those tips before reporting them.
"""
import gzip
import json
import re
import sys


def squash(text):
    return re.sub(r"\s+", "", text or "")


def quote_found(quote, body):
    q = squash(quote)
    return len(q) >= 10 and q in squash(body)


def load_bodies(path):
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return {row["key"]: row["body"] for row in map(json.loads, handle)}


def check(tips, bodies):
    results = []
    for tip in tips:
        body = bodies.get(tip.get("key"), "")
        results.append((tip, bool(body) and quote_found(tip.get("quote", ""), body)))
    return results


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 2
    bodies = load_bodies(argv[1])
    tips = json.loads(open(argv[2], encoding="utf-8").read())
    results = check(tips, bodies)
    for tip, ok in results:
        print(f"{'OK  ' if ok else 'MISS'} {tip.get('key')} {tip.get('quote', '')[:60]}")
    return 0 if all(ok for _tip, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
