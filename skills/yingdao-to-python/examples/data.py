"""python data.py input.csv output.json"""
import csv
import json
from pathlib import Path
import sys


def select_rows(rows):
    return [row["id"] for row in rows if row["status"] == "ready"]


def main(source, target):
    with Path(source).open(encoding="utf-8-sig", newline="") as stream:
        selected = select_rows(csv.DictReader(stream))
    with Path(target).open("x", encoding="utf-8") as stream:
        json.dump(selected, stream, ensure_ascii=False)


if __name__ == "__main__":
    main(*sys.argv[1:])
