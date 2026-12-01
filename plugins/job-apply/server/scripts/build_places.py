"""Makes data/us_places.csv, the places "Within N miles" reads (places.py), from the U.S. Census Bureau's Gazetteer
file of places (a work of the U.S. Government: public domain, 17 U.S.C. 105). A maintainer runs it; the desk never
does, and nothing is looked up online by the desk.

    uv run python scripts/build_places.py              # downloads the pinned file (one GET)
    uv run python scripts/build_places.py --from 2026_Gaz_place_national.zip

The file's SHA-256 must be the pinned one: a new year's file is checked by hand, then URL and SHA256 are updated.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import sys
import zipfile
from pathlib import Path

URL = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2026_Gazetteer/2026_Gaz_place_national.zip"
SHA256 = "af678e2d990827c89ee39b98c82de6e90b693c7361ff0e559ae3076670dd2863"
CLIENT = "job-desk-live-check"
OUT = Path(__file__).resolve().parents[2] / "data" / "us_places.csv"

# the kind a Gazetteer NAME ends with, longest first
_KINDS = ["metropolitan government (balance)", "metro government (balance)", "consolidated government (balance)",
          "unified government (balance)", "metropolitan government", "consolidated government",
          "unified government", "urban county", "city and borough", "zona urbana", "comunidad", "municipality",
          "city (balance)", "town (balance)", "village (balance)", "borough (balance)", "(balance)", "borough",
          "village", "corporation", "city", "town", "CDP"]
_KIND = re.compile(r"\s+(?:" + "|".join(re.escape(k) for k in sorted(_KINDS, key=len, reverse=True)) + r")$")
# (state, the file's name) -> the name job sites write
ALIASES = {
    ("HI", "Urban Honolulu"): "Honolulu",
    ("ID", "Boise City"): "Boise",
    ("TN", "Nashville-Davidson"): "Nashville",
    ("KY", "Louisville/Jefferson County"): "Louisville",
    ("KY", "Lexington-Fayette"): "Lexington",
    ("GA", "Augusta-Richmond County"): "Augusta",
    ("GA", "Athens-Clarke County"): "Athens",
    ("MT", "Butte-Silver Bow"): "Butte",
}
HEADER = ("# U.S. Census Bureau 2026 Gazetteer, places (public domain, 17 U.S.C. 105). Made by "
          f"server/scripts/build_places.py from {URL} (sha256 {SHA256}). Do not edit: run the script.")


def clean(name: str) -> str:
    """A Gazetteer NAME without its kind ("Abanda CDP" is "Abanda"), whitespace folded."""
    return " ".join(_KIND.sub("", name.strip()).split())


def rows_from(raw: bytes) -> list[tuple[str, str, float, float]]:
    """(state, name, lat, lon) for each place of the zip's one text file, one per state and name."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        member = next(n for n in z.namelist() if n.lower().endswith(".txt"))
        text = z.read(member).decode("utf-8")
    best: dict[tuple[str, str], tuple[bool, float, str, float, float]] = {}
    for rec in csv.DictReader(io.StringIO(text), delimiter="|"):
        rec = {k.strip(): (v or "").strip() for k, v in rec.items() if k}
        state = rec["USPS"]
        if state == "PR":
            continue
        name = clean(rec["NAME"])
        if not name:
            continue
        cdp = rec["LSAD"] == "57" or rec["NAME"].endswith(" CDP")
        rank = (not cdp, float(rec["ALAND"] or 0))
        lat, lon = round(float(rec["INTPTLAT"]), 3), round(float(rec["INTPTLONG"]), 3)
        key = (state, " ".join(name.casefold().split()))
        if key not in best or rank > best[key][:2]:
            best[key] = (rank[0], rank[1], name, lat, lon)
    out = {(s, n): (name, lat, lon) for (s, n), (_a, _b, name, lat, lon) in best.items()}
    for (state, file_name), alias in ALIASES.items():
        src = out.get((state, file_name.casefold()))
        if src and (state, alias.casefold()) not in out:
            out[(state, alias.casefold())] = (alias, src[1], src[2])
    return sorted(((s, name, lat, lon) for (s, _n), (name, lat, lon) in out.items()), key=lambda r: (r[0], r[1]))


def csv_text(rows: list[tuple[str, str, float, float]]) -> str:
    buf = io.StringIO(newline="")
    buf.write(HEADER + "\n")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["state", "name", "lat", "lon"])
    for state, name, lat, lon in rows:
        w.writerow([state, name, f"{lat:.3f}", f"{lon:.3f}"])
    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="source", help="a local copy of the zip, instead of downloading it")
    ap.add_argument("--out", default=str(OUT), help="where to write the file (default: data/us_places.csv)")
    args = ap.parse_args(argv)
    if args.source:
        raw = Path(args.source).read_bytes()
    else:
        import httpx

        resp = httpx.get(URL, headers={"User-Agent": CLIENT}, timeout=60, follow_redirects=False)
        if resp.status_code != 200:
            print(f"The download was refused (status {resp.status_code}): nothing was written.")
            return 1
        raw = resp.content
    if hashlib.sha256(raw).hexdigest() != SHA256:
        print("The file's checksum isn't the pinned one: check the new year's file by hand and update URL and "
              "SHA256.")
        return 1
    rows = rows_from(raw)
    Path(args.out).write_text(csv_text(rows), encoding="utf-8", newline="\n")
    print(f"Wrote {len(rows)} places to {args.out}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
