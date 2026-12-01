"""scripts/build_places.py makes data/us_places.csv from the Census Bureau's Gazetteer zip: offline here, from a
made-up zip shaped like it."""

import hashlib
import importlib.util
import io
import zipfile
from pathlib import Path

HEAD = "USPS|GEOID|GEOIDFQ|ANSICODE|NAME|LSAD|FUNCSTAT|ALAND|AWATER|ALAND_SQMI|AWATER_SQMI|INTPTLAT|INTPTLONG"


def load():
    path = Path(__file__).resolve().parents[1] / "scripts" / "build_places.py"
    spec = importlib.util.spec_from_file_location("build_places", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rows(*records):
    lines = [HEAD] + [f"{st}|0|0|0|{name}|{lsad}|S|{land}|0|0|0|{lat}|{lon}"
                      for st, name, lsad, land, lat, lon in records]
    return "\n".join(lines) + "\n"


def make_zip(path: Path, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("2026_Gaz_place_national.txt", text)
    path.write_bytes(buf.getvalue())
    return buf.getvalue()


def test_build_places_makes_the_file_from_the_source(tmp_path, monkeypatch, capsys):
    build = load()
    text = rows(
        ("AZ", "Xville city", "25", 100, "33.1234", "-111.5678"),
        ("AZ", "Xville CDP", "57", 900, "34.0", "-112.0"),
        ("OH", "Yton city (balance)", "25", 10, "40.0004", "-83.0006"),
        ("PR", "San Juan zona urbana", "62", 5, "18.4", "-66.1"),
        ("ID", "Boise City city", "25", 50, "43.6", "-116.2"),
        ("CA", "Ventura, East city", "25", 7, "34.2", "-119.2"),
    )
    zip_path = tmp_path / "gaz.zip"
    raw = make_zip(zip_path, text)
    monkeypatch.setattr(build, "SHA256", hashlib.sha256(raw).hexdigest())
    out = tmp_path / "us_places.csv"
    assert build.main(["--from", str(zip_path), "--out", str(out)]) == 0
    header = ("# U.S. Census Bureau 2026 Gazetteer, places (public domain, 17 U.S.C. 105). Made by "
              f"server/scripts/build_places.py from {build.URL} (sha256 {build.SHA256}). Do not edit: run the script.")
    # (HEADER was made with the real checksum: the file's first line names the pinned one)
    lines = out.read_bytes().decode("utf-8").split("\n")
    assert lines[0].startswith("# U.S. Census Bureau 2026 Gazetteer, places (public domain, 17 U.S.C. 105).")
    assert header.split(" (sha256")[0] in lines[0]
    assert lines[1:] == ["state,name,lat,lon", "AZ,Xville,33.123,-111.568", 'CA,"Ventura, East",34.200,-119.200',
                         "ID,Boise,43.600,-116.200", "ID,Boise City,43.600,-116.200", "OH,Yton,40.000,-83.001", ""]
    assert b"\r" not in out.read_bytes()


def test_a_wrong_checksum_writes_nothing(tmp_path, capsys):
    build = load()
    zip_path = tmp_path / "gaz.zip"
    make_zip(zip_path, rows(("AZ", "Xville city", "25", 1, "33.0", "-111.0")))
    out = tmp_path / "us_places.csv"
    assert build.main(["--from", str(zip_path), "--out", str(out)]) == 1
    assert "The file's checksum isn't the pinned one" in capsys.readouterr().out
    assert not out.exists()
