"""Build the list-updates pack (datapack.py): `job-apply-data.zip` and its `.sha256`, as the data-pack workflow does.

    uv run python scripts/data_pack.py build --data ../data --plugin-json ../.claude-plugin/plugin.json \
        --sha <40 hex> --time <epoch> --out <dir>

Every file under the data folder a pack may hold (config.pack_member) is packed, in order.
The archive is checked with `datapack.validate` as the desk will check it; a refusal exits 1 with the reason.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from job_apply import config, datapack


def build(data: Path, plugin_json: Path, sha: str, time: int, out: Path) -> int:
    plugin = str(json.loads(plugin_json.read_text(encoding="utf-8"))["version"])
    names = [*config.PACK_FIXED, *sorted(f"lists/{p.name}" for p in (data / "lists").glob("*.yaml"))]
    files = {name: (data / name).read_bytes() for name in names if datapack.FILES(name)}
    archive = datapack.pack_bytes(files, sha=sha, time=time, plugin=plugin)
    try:
        datapack.validate(archive, plugin)
    except datapack.PackRefused as e:
        print(f"::error::the pack was refused: {e}", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    (out / datapack.ARCHIVE).write_bytes(archive)
    digest = hashlib.sha256(archive).hexdigest()
    # (as sha256sum writes it: LF line ends on every platform)
    with (out / datapack.CHECKSUM).open("w", encoding="utf-8", newline="\n") as f:
        f.write(f"{digest}  {datapack.ARCHIVE}\n")
    print(f"{datapack.ARCHIVE}: {len(archive)} bytes, sha256 {digest}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    b.add_argument("--data", type=Path, required=True)
    b.add_argument("--plugin-json", type=Path, required=True)
    b.add_argument("--sha", required=True)
    b.add_argument("--time", type=int, required=True)
    b.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    return build(args.data, args.plugin_json, args.sha, args.time, args.out)


if __name__ == "__main__":
    sys.exit(main())
