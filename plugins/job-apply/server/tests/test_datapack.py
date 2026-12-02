"""List updates between versions (datapack.py, designs E1a and E1b): the data pack of `desk_handled.yaml`, the employer
lists and the towns fetched from the repository's own `data-pack` Release. Every fetch goes through a fake Release
(httpx.MockTransport): no test reaches the network. Made-up employers only: the repo is public."""

import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

import httpx
import pytest
import yaml
from conftest import SCRIPTS, run
from test_desk_settings import _calls, _desk

from job_apply import config, datapack, updates

HOME_VERSION = "0.4.21"  # (the installed version in these tests: datapack.MIN_PLUGIN's)
BASE = "https://github.com/sebob2491/Jobs/releases/download/data-pack/"
ARCHIVE_URL, CHECKSUM_URL = BASE + "job-apply-data.zip", BASE + "job-apply-data.zip.sha256"
STORAGE = "https://objects.githubusercontent.com/github-production-release-asset/1234/job-apply-data.zip"
HANDLED = "desk_handled.yaml"
REPO_ROOT = Path(__file__).resolve().parents[4]


def _yaml(names=("Example Fab", "Sample Foundry"), as_of="2026-12-03: made up") -> bytes:
    return yaml.safe_dump({"as_of": as_of, "employers": list(names)}).encode("utf-8")


def _epoch(day: str = "2026-12-03", at: str = "15:30:12") -> int:
    return int(datetime.datetime.fromisoformat(f"{day}T{at}+00:00").timestamp())


def _pack(names=("Example Fab", "Sample Foundry"), day="2026-12-03", plugin=HOME_VERSION) -> bytes:
    return datapack.pack_bytes({HANDLED: _yaml(names)}, sha="a" * 40, time=_epoch(day), plugin=plugin)


def _manifest(files: dict[str, bytes], **over) -> dict:
    out = {"format": 1, "version": "2026.1203.153012", "date": "2026-12-03", "sha": "b" * 40, "plugin": HOME_VERSION,
           "min_plugin": HOME_VERSION, "files": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}}
    out.update(over)
    return out


def _zip(members: list[tuple[str, bytes]], *, compress=zipfile.ZIP_STORED, flags=0) -> bytes:
    """A zip of exactly these members, in this order (the names as given: nothing a real build would write)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, data in members:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = compress
            zf.writestr(info, data)
    raw = out.getvalue()
    if flags:  # (zipfile clears the flag as it writes: set it in each central directory entry, where readers look)
        raw = re.sub(rb"(PK\x01\x02.{4})(.)", lambda m: m[1] + bytes([m[2][0] | flags]), raw, flags=re.S)
    return raw


def _built(manifest: dict | None = None, files: dict[str, bytes] | None = None, **over) -> bytes:
    """A pack with this manifest (as the good one's, with `over`) and these files."""
    files = {HANDLED: _yaml()} if files is None else files
    m = _manifest(files, **over) if manifest is None else manifest
    return _zip([(datapack.MANIFEST, (json.dumps(m, indent=1) + "\n").encode("utf-8")), *files.items()])


def _checksum(archive: bytes) -> bytes:
    return f"{hashlib.sha256(archive).hexdigest()}  job-apply-data.zip\n".encode("ascii")


class Release:
    """GitHub's `data-pack` Release as the desk meets it: the checksum, and the archive sent on to storage (a 302, as
    GitHub does); 404 for anything else. `seen`: each request (url, headers)."""

    def __init__(self, archive: bytes, checksum: bytes | None = None, *, archive_answer=None) -> None:
        self.archive, self.checksum = archive, _checksum(archive) if checksum is None else checksum
        self.archive_answer = archive_answer  # a function from the request, for what the storage says
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        url = str(request.url)
        if url == CHECKSUM_URL:
            return httpx.Response(200, content=self.checksum)
        if url == ARCHIVE_URL:
            return httpx.Response(302, headers={"location": STORAGE})
        if url == STORAGE:
            return self.archive_answer(request) if self.archive_answer else httpx.Response(200, content=self.archive)
        return httpx.Response(404)

    @property
    def urls(self) -> list[str]:
        return [str(r.url) for r in self.seen]

    def pack(self) -> "datapack.DataPack":
        return datapack.DataPack(transport=httpx.MockTransport(self))


@pytest.fixture(autouse=True)
def looking(monkeypatch, loop):
    """Looks allowed (conftest turns them off), this copy's version the pack's, no hard switch."""
    monkeypatch.setenv("JOB_APPLY_NO_UPDATE_CHECK", "0")
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT", raising=False)
    monkeypatch.setattr(config, "plugin_version", lambda: HOME_VERSION)
    config._pack_cache.clear()


def refresh(pack, **kw):
    kw.setdefault("kind", "plugin")
    kw.setdefault("filling", lambda: False)
    run(pack.refresh(**kw))


def install(archive: bytes) -> None:
    """A pack put in use with no network (as refresh would): checked, written, named by current.json."""
    manifest, files = datapack.validate(archive, HOME_VERSION)
    target = datapack.folder() / manifest["version"]
    target.mkdir(parents=True)
    (target / datapack.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    for name, data in files.items():
        (target / name).parent.mkdir(exist_ok=True)
        (target / name).write_bytes(data)
    (datapack.folder() / "current.json").write_text(
        json.dumps({"version": manifest["version"], "archive_sha256": hashlib.sha256(archive).hexdigest()}),
        encoding="utf-8")


def shipped() -> Path:
    return config.PLUGIN_ROOT / "data" / HANDLED


def set_profile_setting(job_apply_home, **settings) -> None:
    path = job_apply_home / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["settings"].update(settings)
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")


# ------------------------------------------------------------------ 1 and 2: the good path, and where it comes from
def test_a_good_pack_is_used_for_the_handled_list_and_the_page_says_its_date(job_apply_home):
    release = Release(_pack())
    pack = release.pack()
    before = config.handled_employers()
    assert pack.state() == {"on": True, "date": None, "version": None}
    refresh(pack)
    assert config.handled_employers() == {"example fab", "sample foundry"} != before
    assert pack.state() == {"on": True, "date": "2026-12-03", "version": "2026.1203.153012"}
    assert release.urls == [CHECKSUM_URL, ARCHIVE_URL, STORAGE]
    for request in release.seen:  # (plain downloads: nothing of the person's, no cookie, no query)
        assert request.url.query == b"" and "cookie" not in request.headers and request.method == "GET"
        assert request.url.scheme == "https"
    assert [p.name for p in datapack.folder().iterdir() if p.is_dir()] == ["2026.1203.153012"]


def test_the_addresses_come_from_the_installed_plugin_json_alone(tmp_path, monkeypatch):
    root = tmp_path / "plugin"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"repository": "https://github.com/someone/Else.git", "version": "0.4.21"}), encoding="utf-8")
    monkeypatch.setattr(config, "PLUGIN_ROOT", root)
    base = "https://github.com/someone/Else/releases/download/data-pack/"
    assert updates.data_url("job-apply-data.zip") == base + "job-apply-data.zip"
    assert updates.data_url("job-apply-data.zip.sha256") == base + "job-apply-data.zip.sha256"
    for other in ("other.zip", "../job-apply-data.zip", "JobDeskSetup.exe", "", "job-apply-data.zip?x=1"):
        assert updates.data_url(other) is None
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"repository": "http://evil.example/x/y"}),
                                                          encoding="utf-8")
    assert updates.data_url("job-apply-data.zip") is None
    assert (datapack.TAG, datapack.ARCHIVE, datapack.CHECKSUM) == ("data-pack", "job-apply-data.zip",
                                                                   "job-apply-data.zip.sha256")


# ------------------------------------------------------------------ 3 to 6: the download
def test_a_checksum_that_doesnt_match_keeps_the_shipped_list_and_tries_again_in_an_hour():
    release = Release(_pack(), checksum=_checksum(b"another file"))
    pack = release.pack()
    refresh(pack)
    assert not datapack.folder().joinpath("current.json").exists()
    assert config.data_file(HANDLED) == shipped() and pack.state()["date"] is None
    soon = json.loads((datapack.folder() / "checked.json").read_text(encoding="utf-8"))["next"] - time.time()
    assert datapack.RETRY_SOON - 60 < soon <= datapack.RETRY_SOON
    assert [p for p in datapack.folder().iterdir() if p.name.startswith(".incoming")] == []


@pytest.mark.parametrize("line", [lambda d: d.upper() + "  job-apply-data.zip\n",
                                  lambda d: d + "  job-apply-data.zip\n" + d + "  job-apply-data.zip\n",
                                  lambda d: d + "  JobDeskSetup.exe\n",
                                  lambda d: d[:63] + "  job-apply-data.zip\n",
                                  lambda d: d + " job-apply-data.zip\n"],
                         ids=["upper case", "second line", "another file", "63 hex", "one space"])
def test_a_checksum_file_in_any_other_shape_is_refused(line):
    archive = _pack()
    release = Release(archive, checksum=line(hashlib.sha256(archive).hexdigest()).encode("ascii"))
    refresh(release.pack())
    assert release.urls == [CHECKSUM_URL]  # (the archive isn't even asked for)
    assert config.data_file(HANDLED) == shipped()


@pytest.mark.parametrize("how", ["header", "stream"])
def test_an_archive_over_the_limit_is_refused_from_its_header_and_while_it_streams(how):
    """A good pack (so only its size can refuse it) that is said, or turns out, to be over the limit."""
    good = _pack()
    sent: list[int] = []
    if how == "header":  # (the header says its size ahead: none of it is read)
        def answer(request):
            sent.append(1)
            return httpx.Response(200, headers={"content-length": str(datapack.MAX_ARCHIVE + 1)}, content=good)
    else:  # (no size said: it stops as it streams, past the limit)
        def answer(request):
            def chunks():
                for _ in range(datapack.MAX_ARCHIVE // 65536 + 8):
                    sent.append(1)
                    yield b"\0" * 65536
            return httpx.Response(200, content=chunks())
    release = Release(good, archive_answer=answer)
    refresh(release.pack())
    assert not (datapack.folder() / "current.json").exists() and config.data_file(HANDLED) == shipped()
    if how == "stream":
        assert len(sent) < datapack.MAX_ARCHIVE // 65536 + 8  # (the rest was never read)


def test_an_archive_over_the_limit_is_refused_by_validate_too():
    out = io.BytesIO(_pack())
    with zipfile.ZipFile(out, "a") as zf:
        zf.comment = b"x" * 65535
    assert len(out.getvalue()) < datapack.MAX_ARCHIVE
    datapack.validate(out.getvalue(), HOME_VERSION)  # (a comment alone is no reason)
    with pytest.raises(datapack.PackRefused, match="too big"):
        datapack.validate(_pack() + b"\0" * datapack.MAX_ARCHIVE, HOME_VERSION)


def test_a_redirect_to_anything_but_https_is_refused():
    release = Release(_pack(), archive_answer=lambda r: httpx.Response(200, content=b""))
    original = release.__call__

    def to_http(request):
        if str(request.url) == ARCHIVE_URL:
            release.seen.append(request)
            return httpx.Response(302, headers={"location": "http://objects.githubusercontent.com/job-apply-data.zip"})
        return original(request)

    pack = datapack.DataPack(transport=httpx.MockTransport(to_http))
    refresh(pack)
    assert not (datapack.folder() / "current.json").exists()
    assert not any(u.startswith("http://") for u in release.urls)


# ------------------------------------------------------------------ 7 to 12: what a pack may hold
@pytest.mark.parametrize("name", ["../desk_handled.yaml", "/desk_handled.yaml", "lists/x.yaml", "Desk_Handled.yaml",
                                  "desk_handled.yaml/", "never.py", "C:\\desk_handled.yaml", "x/../desk_handled.yaml",
                                  "lists\\x.yaml"])
def test_a_member_with_an_unexpected_name_refuses_the_whole_pack(name):
    files = {HANDLED: _yaml()}
    archive = _zip([(datapack.MANIFEST, json.dumps(_manifest(files)).encode("utf-8")), *files.items(),
                    (name, b"employers: [x]\n")])
    with pytest.raises(datapack.PackRefused):
        datapack.validate(archive, HOME_VERSION)
    release = Release(archive)
    refresh(release.pack())
    assert config.data_file(HANDLED) == shipped() and not (datapack.folder() / "current.json").exists()


@pytest.mark.parametrize("what", ["compressed", "encrypted", "oversized"])
def test_a_compressed_or_encrypted_or_oversized_member_refuses_the_pack(what):
    files = {HANDLED: _yaml()}
    manifest = json.dumps(_manifest(files)).encode("utf-8")
    if what == "compressed":
        archive = _zip([(datapack.MANIFEST, manifest), *files.items()], compress=zipfile.ZIP_DEFLATED)
    elif what == "encrypted":
        archive = _zip([(datapack.MANIFEST, manifest), *files.items()], flags=0x1)
    else:
        big = {HANDLED: _yaml() + b"#" * datapack.MAX_MEMBER}
        archive = _zip([(datapack.MANIFEST, json.dumps(_manifest(big)).encode("utf-8")), *big.items()])
    with pytest.raises(datapack.PackRefused):
        datapack.validate(archive, HOME_VERSION)


def test_a_pack_with_too_many_members_or_a_name_twice_or_no_manifest_is_refused():
    files = {HANDLED: _yaml()}
    manifest = (datapack.MANIFEST, json.dumps(_manifest(files)).encode("utf-8"))
    many = _zip([manifest, *[(f"m{i}.yaml", b"") for i in range(datapack.MAX_MEMBERS)]])
    twice = _zip([manifest, *files.items(), *files.items()])
    none = _zip(list(files.items()))
    for archive in (many, twice, none, b"not a zip at all"):
        with pytest.raises(datapack.PackRefused):
            datapack.validate(archive, HOME_VERSION)


@pytest.mark.parametrize("change", [
    lambda m: m.update(other=1), lambda m: m.pop("sha"), lambda m: m.update(format=2), lambda m: m.update(format=True),
    lambda m: m.update(format="1"), lambda m: m.update(version="2026.12.x"), lambda m: m.update(version=5),
    lambda m: m.update(date="2026-13-40"), lambda m: m.update(date="2026-1-3"), lambda m: m.update(sha="A" * 40),
    lambda m: m.update(sha="b" * 39), lambda m: m.update(plugin="v0.4.21"), lambda m: m.update(min_plugin=""),
    lambda m: m.update(files=[]), lambda m: m.update(files={HANDLED: "z" * 64}),
    lambda m: m.update(files={HANDLED: "a" * 64}),  # (a well-formed hash that isn't the file's)
    lambda m: m.update(files={HANDLED: m["files"][HANDLED], "never.py": "a" * 64}),
    lambda m: m.update(files={}),  # (a data file the manifest doesn't name)
], ids=range(18))
def test_a_manifest_with_another_key_format_or_hash_refuses_the_pack(change):
    files = {HANDLED: _yaml()}
    manifest = _manifest(files)
    change(manifest)
    with pytest.raises(datapack.PackRefused):
        datapack.validate(_built(manifest=manifest, files=files), HOME_VERSION)
    datapack.validate(_built(files=files), HOME_VERSION)  # (and the unchanged one passes)


def test_a_manifest_that_isnt_json_or_isnt_an_object_is_refused():
    for body in (b"\xff\xfe", b"[1]", b"not json", b'"x"'):
        with pytest.raises(datapack.PackRefused):
            datapack.validate(_zip([(datapack.MANIFEST, body), (HANDLED, _yaml())]), HOME_VERSION)


def test_a_pack_that_needs_a_newer_plugin_or_was_built_before_this_version_is_ignored():
    needs = _built(min_plugin="0.4.22")
    older = _built(plugin="0.4.20")
    for archive in (needs, older):
        with pytest.raises(datapack.PackRefused):
            datapack.validate(archive, HOME_VERSION)
        refresh(Release(archive).pack())
        assert config.data_file(HANDLED) == shipped()
    datapack.validate(_built(plugin="0.4.22", min_plugin="0.4.21"), HOME_VERSION)  # (later than this version: fine)


def test_a_pack_never_goes_backwards():
    first = Release(_pack(day="2026-12-03"))
    pack = first.pack()
    refresh(pack)
    assert pack.state()["date"] == "2026-12-03"
    older = Release(_pack(names=("Older Fab",), day="2026-12-01"))
    refresh(older.pack(), now=True)
    assert len(older.urls) == 3  # (it was fetched, checked, and left)
    assert pack.state()["date"] == "2026-12-03" and config.handled_employers() == {"example fab", "sample foundry"}
    same = Release(_pack(names=("Same Time Fab",), day="2026-12-03"))
    refresh(same.pack(), now=True)
    assert config.handled_employers() == {"example fab", "sample foundry"}  # (the same version is no newer)
    newer = Release(_pack(names=("Newer Fab",), day="2026-12-04"))
    refresh(newer.pack(), now=True)
    assert config.handled_employers() == {"newer fab"} and pack.state()["date"] == "2026-12-04"
    assert [p.name for p in datapack.folder().iterdir() if p.is_dir()] == ["2026.1204.153012"]


def test_the_pack_in_use_is_not_downloaded_again_when_the_checksum_is_the_same():
    release = Release(_pack())
    refresh(release.pack())
    refresh(release.pack(), now=True)
    assert release.urls == [CHECKSUM_URL, ARCHIVE_URL, STORAGE, CHECKSUM_URL]


BIG_NAMES = [f"Fab {i}" for i in range(501)]


@pytest.mark.parametrize("body", [
    b"employers: [Example Fab]\nextra: 1\n",
    b"as_of: x\n",
    b"employers: [1]\n",
    b"employers: [Example Fab, 7]\n",
    ("employers: [" + "a" * 121 + "]\n").encode(),
    ("employers: [" + ", ".join(BIG_NAMES) + "]\n").encode(),
    b"employers: []\n",
    b"employers: [Example Fab, EXAMPLE FAB]\n",
    "employers: [\"Example\\u200bFab\"]\n".encode(),
    b"employers: [\"Example\\x07Fab\"]\n",
    b"employers: ['   ']\n",
    b"employers: Example Fab\n",
    b"- employers\n",
    b"as_of: 12\nemployers: [Example Fab]\n",
    ("as_of: " + "x" * 301 + "\nemployers: [Example Fab]\n").encode(),
    b"base: &a [Example Fab]\nemployers: *a\n",
    b"employers: [&a Example Fab, Sample Foundry]\nas_of: *a\n",
    b"employers: [\xff\xfe]\n",
    b"employers: [Example Fab\n",
], ids=["another top key", "no employers", "a number", "a number beside a name", "121 characters", "501 names",
        "none", "a duplicate in other case", "zero width", "a control character", "blank", "not a list", "a list",
        "as_of a number", "as_of too long", "an alias", "an alias in as_of", "not utf-8", "not yaml"])
def test_a_handled_list_outside_its_schema_refuses_the_pack(body):
    archive = _built(files={HANDLED: body})
    with pytest.raises(datapack.PackRefused):
        datapack.validate(archive, HOME_VERSION)
    refresh(Release(archive).pack())
    assert config.data_file(HANDLED) == shipped()
    datapack.validate(_built(files={HANDLED: b"as_of: ok\nemployers: [Example Fab, 'Sample Foundry']\n"}), HOME_VERSION)


def test_a_file_that_multiplies_itself_through_aliases_is_refused_before_it_expands():
    laughs = "a: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"{c}: &{c} [*{p}, *{p}, *{p}, *{p}, *{p}, *{p}, *{p}, *{p}, *{p}]\n"
        for p, c in zip("abcdefgh", "bcdefghi")) + "employers: [Example Fab]\n"
    with pytest.raises(datapack.PackRefused):
        datapack.validate(_built(files={HANDLED: laughs.encode()}), HOME_VERSION)


# ------------------------------------------------------------------ 13 to 16: when it looks
@pytest.mark.parametrize("case", ["practice mode", "never submit", "test identity", "switched off", "from source",
                                  "no update check"])
def test_nothing_is_fetched_in_practice_mode_with_never_submit_for_the_test_identity_switched_off_or_from_source(
        case, job_apply_home, monkeypatch):
    kind = "plugin"
    if case == "practice mode":
        set_profile_setting(job_apply_home, submit_mode="dry_run")
    elif case == "never submit":
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    elif case == "test identity":
        monkeypatch.setattr(config, "live_test_identity", lambda email: True)
    elif case == "switched off":
        set_profile_setting(job_apply_home, data_updates=False)
    elif case == "from source":
        kind = "manual"
    else:
        monkeypatch.setenv("JOB_APPLY_NO_UPDATE_CHECK", "1")
    release = Release(_pack())
    reads = []
    load = config.Profile.load
    monkeypatch.setattr(config.Profile, "load", classmethod(lambda cls, *a, **k: reads.append(1) or load(*a, **k)))
    refresh(release.pack(), kind=kind, now=True)
    assert release.seen == [] and not datapack.folder().exists()
    if case in ("never submit", "no update check"):
        assert reads == []  # (decided before the profile is read)


def test_nothing_is_fetched_when_the_profile_cant_be_read(job_apply_home):
    (job_apply_home / "profile.yaml").write_text("settings: [unclosed\n", encoding="utf-8")
    release = Release(_pack())
    refresh(release.pack(), now=True)
    assert release.seen == []


def test_nothing_is_fetched_or_installed_while_a_job_is_being_filled():
    busy = Release(_pack())
    refresh(busy.pack(), filling=lambda: True)
    assert busy.seen == [] and not datapack.folder().exists()
    # (a job that began while the pack downloaded: it is downloaded and checked, never installed, and tried again)
    calls = []

    def starts_meanwhile() -> bool:
        calls.append(1)
        return len(calls) >= 2

    release = Release(_pack())
    pack = release.pack()
    refresh(pack, filling=starts_meanwhile)
    assert len(release.urls) == 3 and pack.state()["date"] is None and not (datapack.folder() / "current.json").exists()
    assert json.loads((datapack.folder() / "checked.json").read_text(encoding="utf-8"))["next"] <= time.time()
    refresh(pack)  # (the next tick: due at once)
    assert pack.state()["date"] == "2026-12-03"


def test_at_most_one_look_a_day_across_restarts():
    release = Release(_pack())
    refresh(release.pack())
    seen = len(release.seen)
    stamp = json.loads((datapack.folder() / "checked.json").read_text(encoding="utf-8"))
    assert stamp["next"] - stamp["at"] == datapack.CHECK_EVERY
    refresh(release.pack())  # (a desk started again: another DataPack, the same file)
    refresh(release.pack())
    assert len(release.seen) == seen
    (datapack.folder() / "checked.json").write_text(json.dumps({"at": 0, "next": 1}), encoding="utf-8")
    refresh(release.pack())
    assert len(release.seen) > seen  # (a day later: it looks)
    (datapack.folder() / "checked.json").write_text("not json", encoding="utf-8")
    seen = len(release.seen)
    refresh(release.pack())
    assert len(release.seen) > seen  # (a file that doesn't read: due)


def test_a_look_is_stamped_before_it_begins_so_a_crash_cant_repeat_it():
    def fail(request):
        raise httpx.ConnectError("offline")

    refresh(datapack.DataPack(transport=httpx.MockTransport(fail)))
    stamp = json.loads((datapack.folder() / "checked.json").read_text(encoding="utf-8"))
    assert stamp["next"] > stamp["at"] + datapack.CHECK_EVERY - 5


def _current() -> dict:
    return json.loads((datapack.folder() / "current.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("failure", ["offline", "500", "not a zip", "validate raises", "too slow"])
def test_any_failure_says_nothing_and_changes_nothing(failure, monkeypatch, caplog):
    first = Release(_pack(names=("Example Fab",), day="2026-12-01"))
    pack = first.pack()
    refresh(pack)
    before = (pack.state(), config.handled_employers(), _current())
    newer = _pack(names=("Newer Fab",), day="2026-12-04")
    if failure == "offline":
        def respond(request):
            raise httpx.ConnectError("offline")
    elif failure == "500":
        def respond(request):
            return httpx.Response(500)
    elif failure == "not a zip":
        respond = Release(b"plain text", checksum=_checksum(b"plain text"))
    else:
        respond = Release(newer)
        if failure == "validate raises":
            def boom(*a, **k):
                raise RuntimeError("inside validate")

            monkeypatch.setattr(datapack, "validate", boom)
        else:
            monkeypatch.setattr(datapack, "TOTAL_TIMEOUT", 0.05)

            async def slow(*a, **k):
                import asyncio
                await asyncio.sleep(5)

            monkeypatch.setattr(updates, "read", slow)
    with caplog.at_level("INFO", logger="job_apply.datapack"):
        refresh(datapack.DataPack(transport=httpx.MockTransport(respond)), now=True)
    after = (pack.state(), config.handled_employers(), _current())
    assert after == before
    assert [p.name for p in datapack.folder().iterdir() if p.name.startswith(".incoming")] == []
    assert any("weren't taken" in r.getMessage() for r in caplog.records)


def test_a_failure_with_no_pack_in_use_leaves_the_shipped_list_and_no_folder_but_the_stamp():
    refresh(datapack.DataPack(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert config.data_file(HANDLED) == shipped()
    assert sorted(p.name for p in datapack.folder().iterdir()) == ["checked.json"]


# ------------------------------------------------------------------ 17 and 18: what is in use
def test_never_submit_always_reads_the_shipped_files(monkeypatch):
    install(_pack())
    in_use = config.data_file(HANDLED)
    assert in_use != shipped() and in_use.parent.parent == datapack.folder()
    assert config.handled_employers() == {"example fab", "sample foundry"}
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    assert config.data_file(HANDLED) == shipped()
    assert "example fab" not in config.handled_employers()


def test_a_file_that_isnt_a_packs_is_always_the_shipped_one():
    install(_pack())
    assert config.data_file("question_bank.yaml") == config.PLUGIN_ROOT / "data" / "question_bank.yaml"  # (not in it)
    assert config.data_file("lists/semiconductor-az.yaml") == (
        config.PLUGIN_ROOT / "data" / "lists/semiconductor-az.yaml")
    assert config.data_file("../profile.yaml") == config.PLUGIN_ROOT / "data" / "../profile.yaml"


@pytest.mark.parametrize("damage", ["current names a version that isn't one", "no manifest", "file missing",
                                    "pack for an older version", "pack needing a newer one", "current isn't json"])
def test_a_pack_that_cant_be_read_back_is_not_used(damage):
    install(_pack())
    version = _current()["version"]
    base = datapack.folder() / version
    if damage.startswith("current names"):
        (datapack.folder() / "current.json").write_text(json.dumps({"version": "../x"}), encoding="utf-8")
    elif damage == "no manifest":
        (base / datapack.MANIFEST).unlink()
    elif damage == "file missing":
        (base / HANDLED).unlink()
    elif damage == "pack for an older version":
        manifest = json.loads((base / datapack.MANIFEST).read_text(encoding="utf-8"))
        manifest["plugin"] = "0.4.20"
        (base / datapack.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    elif damage == "pack needing a newer one":
        manifest = json.loads((base / datapack.MANIFEST).read_text(encoding="utf-8"))
        manifest["min_plugin"] = "0.4.22"
        (base / datapack.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    else:
        (datapack.folder() / "current.json").write_text("{", encoding="utf-8")
    config._pack_cache.clear()
    assert config.data_file(HANDLED) == shipped()


def test_a_pack_changed_on_disk_or_older_than_the_installed_version_is_removed_at_start(monkeypatch):
    archive = _pack()
    install(archive)
    pack = datapack.DataPack()
    pack.verify_active()  # (as it was: kept)
    assert (datapack.folder() / "current.json").exists()
    version = _current()["version"]
    (datapack.folder() / version / HANDLED).write_bytes(_yaml(("Tampered Fab",)))
    pack.verify_active()
    assert not datapack.folder().exists() and config.data_file(HANDLED) == shipped()
    install(archive)
    shutil.rmtree(datapack.folder() / version / HANDLED, ignore_errors=True)
    (datapack.folder() / version / HANDLED).unlink()
    pack.verify_active()  # (a file gone)
    assert not datapack.folder().exists()
    install(archive)
    monkeypatch.setattr(config, "plugin_version", lambda: "0.4.22")  # (the person updated the plugin since)
    pack.verify_active()
    assert not datapack.folder().exists()


def test_verify_active_never_raises_on_damage():
    datapack.folder().mkdir(parents=True)
    for text in ("{", "[]", '{"version": 5}', '{"version": "1.2"}'):
        datapack.folder().mkdir(parents=True, exist_ok=True)
        (datapack.folder() / "current.json").write_text(text, encoding="utf-8")
        datapack.DataPack().verify_active()


# ------------------------------------------------------------------ 19 and 20: the switch
def test_turning_the_switch_off_deletes_the_pack_and_the_page_says_the_shipped_lists(srv, job_apply_home, monkeypatch):
    install(_pack())
    monkeypatch.setenv("JOB_APPLY_NO_UPDATE_CHECK", "1")  # (the desk's own watch looks at nothing)
    on = ("POST", "/api/profile/settings", {"key": "data_updates", "value": True})
    off = ("POST", "/api/profile/settings", {"key": "data_updates", "value": False})
    state = ("GET", "/api/state", None)
    [(_, first), (code, answer), (_, second)] = _calls(_desk(srv), [state, off, state])
    assert first["data_pack"] == {"on": True, "date": "2026-12-03", "version": "2026.1203.153012"}
    assert code == 200 and answer["data_updates"] is False
    assert second["data_pack"] == {"on": False, "date": None, "version": None}
    assert second["settings"]["data_updates"] is False
    assert not datapack.folder().exists()
    assert yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))["settings"][
        "data_updates"] is False
    [(_, again), (_, fourth)] = _calls(_desk(srv), [on, state])
    assert again["data_updates"] is True
    # (on again: the shipped lists, until it looks)
    assert fourth["data_pack"] == {"on": True, "date": None, "version": None}
    assert json.loads((datapack.folder() / "checked.json").read_text(encoding="utf-8"))["next"] == 0


@pytest.mark.parametrize("value", ["false", 0, 1, "no", None, [], "off"])
def test_the_settings_route_takes_data_updates_only_as_true_or_false(srv, job_apply_home, value):
    install(_pack())
    before = (job_apply_home / "profile.yaml").read_bytes()
    ask = ("POST", "/api/profile/settings", {"key": "data_updates", "value": value})
    [(status, answer)] = _calls(_desk(srv), [ask])
    assert status == 400 and answer == {"error": "That switch is either on or off."}
    assert (job_apply_home / "profile.yaml").read_bytes() == before
    assert (datapack.folder() / "current.json").exists()


def test_the_pack_is_not_read_for_a_desk_in_practice_mode_by_environment(srv, monkeypatch):
    install(_pack())
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    [(_, answer)] = _calls(_desk(srv), [("GET", "/api/state", None)])
    assert answer["data_pack"]["date"] is None and "example fab" not in config.handled_employers()


# ------------------------------------------------------------------ 21 and 22: publishing
def _build_script():
    spec = importlib.util.spec_from_file_location("data_pack_script", SCRIPTS / "data_pack.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_building_twice_gives_the_same_bytes_and_the_build_validates_what_it_wrote(tmp_path, capsys):
    files = {HANDLED: _yaml()}
    assert datapack.pack_bytes(files, sha="c" * 40, time=_epoch("2025-12-03"), plugin="0.4.21") == datapack.pack_bytes(
        files, sha="c" * 40, time=_epoch("2025-12-03"), plugin="0.4.21")
    built = datapack.pack_bytes(files, sha="c" * 40, time=_epoch("2025-12-03"), plugin="0.4.21")
    with zipfile.ZipFile(io.BytesIO(built)) as zf:
        assert [i.filename for i in zf.infolist()] == ["manifest.json", HANDLED]
        for info in zf.infolist():
            assert (info.compress_type, info.date_time, info.create_system, info.external_attr) == (
                zipfile.ZIP_STORED, (1980, 1, 1, 0, 0, 0), 3, 0o644 << 16)
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["version"] == "2025.1203.153012" and manifest["date"] == "2025-12-03"
    script = _build_script()
    data = REPO_ROOT / "plugins" / "job-apply" / "data"
    plugin_json = tmp_path / "plugin.json"
    plugin_json.write_text(json.dumps({"version": datapack.MIN_PLUGIN}), encoding="utf-8")

    def build(out, sha="d" * 40):
        return script.main(["build", "--data", str(data), "--plugin-json", str(plugin_json), "--sha", sha,
                            "--time", str(_epoch("2025-12-03")), "--out", str(out)])

    assert build(tmp_path / "one") == 0 and build(tmp_path / "two") == 0
    archive = (tmp_path / "one" / "job-apply-data.zip").read_bytes()
    assert archive == (tmp_path / "two" / "job-apply-data.zip").read_bytes()
    line = (tmp_path / "one" / "job-apply-data.zip.sha256").read_bytes()
    assert re.fullmatch(rb"[0-9a-f]{64}  job-apply-data\.zip\n", line) and line == _checksum(archive)
    manifest, got = datapack.validate(archive, datapack.MIN_PLUGIN)
    assert got[HANDLED] == (data / HANDLED).read_bytes()  # (the repository's file, byte for byte)
    assert manifest["sha"] == "d" * 40
    # (a build the desk would refuse exits 1 with the reason, and writes nothing)
    plugin_json.write_text(json.dumps({"version": "0.0.1"}), encoding="utf-8")
    assert build(tmp_path / "refused") == 1 and not (tmp_path / "refused").exists()
    assert "refused" in capsys.readouterr().err


def test_the_shipped_handled_list_passes_the_schema():
    datapack.validate(_pack(names=tuple(yaml.safe_load(shipped().read_text(encoding="utf-8"))["employers"])),
                      HOME_VERSION)
    datapack._check_handled(shipped().read_bytes())


def test_the_pack_files_and_folder_are_the_same_in_config_and_datapack():
    assert datapack.FILES is config.pack_member and datapack.FOLDER == config.PACK_FOLDER
    assert datapack.FORMAT == 1 and re.fullmatch(r"\d+\.\d+\.\d+", datapack.MIN_PLUGIN)


def test_the_workflow_builds_read_only_and_publishes_in_a_job_that_runs_no_repository_code():
    text = (REPO_ROOT / ".github" / "workflows" / "data-pack.yml").read_text(encoding="utf-8")
    flow = yaml.safe_load(text)
    uses = re.findall(r"uses:\s*(\S+)", text)
    assert uses and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in uses), uses
    assert len(re.findall(r"--latest=false", text)) == 2  # (on create and on edit)
    assert 'case "$latest" in' in text and "releases/latest" in text
    paths = flow[True]["push"]["paths"]  # ("on" reads as True)
    assert flow[True]["push"]["branches"] == ["main"]
    assert {"plugins/job-apply/data/desk_handled.yaml", "plugins/job-apply/data/companies.yaml",
            "plugins/job-apply/data/lists/**", "plugins/job-apply/data/places.yaml"} <= set(paths)
    assert flow["permissions"] == {"contents": "read"}
    assert flow["concurrency"]["cancel-in-progress"] is False
    jobs = flow["jobs"]
    assert list(jobs) == ["build", "publish"]
    assert jobs["build"]["permissions"] == {"contents": "read"}
    assert jobs["publish"]["permissions"] == {"contents": "write"} and jobs["publish"]["needs"] == "build"
    for job in jobs.values():  # (a manual run from another branch publishes nothing)
        assert job["if"] == "github.ref == 'refs/heads/main'"
    checkout = [step for step in jobs["build"]["steps"] if "actions/checkout" in step.get("uses", "")]
    assert len(checkout) == 1 and checkout[0]["with"] == {"persist-credentials": False}
    # (publish: no checkout, nothing installed, no repository script: the artifact and gh alone)
    publish = jobs["publish"]["steps"]
    assert [step["uses"].split("@")[0] for step in publish if "uses" in step] == ["actions/download-artifact"]
    commands = " ".join(step.get("run", "") for step in publish)
    assert commands and not re.search(r"\b(uv|pip|python|pytest|npm)\b|scripts/|plugins/|\./", commands), commands
    assert "upload-artifact" in yaml.safe_dump(jobs["build"]["steps"])
    # (the archive before its checksum; only these two files; the tag is data-pack)
    assert text.index("upload data-pack job-apply-data.zip ") < text.index("upload data-pack job-apply-data.zip.sha256")
    assert "gh release create data-pack job-apply-data.zip job-apply-data.zip.sha256" in text
    assert "tests/test_data_files.py tests/test_datapack.py" in text and "scripts/data_pack.py build" in text
    # (a latest Release that isn't a version's fails loudly, and says what to do)
    assert "::error::" in text and "windows-installer workflow" in text and "exit 1" in text


def test_this_module_reaches_the_network_only_through_updates_fetch():
    source = Path(datapack.__file__).read_text(encoding="utf-8")
    assert "httpx.get" not in source and "urlopen" not in source and "requests" not in source
    assert "extractall" not in source and ".extract(" not in source
    assert sys.modules["job_apply.datapack"].updates is updates


def test_the_desks_client_is_exactly_the_updates_clients_options():
    seen = {}
    real = httpx.AsyncClient

    def spy(**options):
        seen.update(options)
        return real(**options)

    import job_apply.updates as u
    original = u.httpx.AsyncClient
    u.httpx.AsyncClient = spy  # type: ignore[misc]
    try:
        run(u.client().aclose())
    finally:
        u.httpx.AsyncClient = original  # type: ignore[misc]
    assert seen == {"timeout": 30, "follow_redirects": False}


# ------------------------------------------------------------------ the security review's findings
def test_switched_off_in_the_profile_file_means_off_everywhere(job_apply_home):
    """The setting written by hand (not through the page) with a pack on disk: the shipped list is read at once, the
    page says so, and the start and the next look delete the pack."""
    install(_pack())
    assert config.handled_employers() == {"example fab", "sample foundry"}
    set_profile_setting(job_apply_home, data_updates=False)
    assert config.data_file(HANDLED) == shipped() and "example fab" not in config.handled_employers()
    pack = datapack.DataPack()
    assert pack.state() == {"on": False, "date": None, "version": None}
    assert (datapack.folder() / "current.json").exists()  # (still on disk until one of the next two)
    pack.verify_active()
    assert not datapack.folder().exists()
    install(_pack())
    release = Release(_pack())
    refresh(release.pack(), now=True)
    assert release.seen == [] and not datapack.folder().exists()


def test_a_pack_that_cant_be_fully_deleted_is_still_unused_and_the_next_start_finishes(job_apply_home, monkeypatch):
    """A file that can't be deleted (Windows: in use): current.json goes first, so the pack is already unused."""
    install(_pack())
    real = Path.unlink

    def locked(self, *a, **k):
        if self.name == HANDLED:
            raise PermissionError("in use")
        return real(self, *a, **k)

    real_rmtree = shutil.rmtree

    def partial(path, *a, **k):  # (a Windows folder with a locked file: the rest goes, the folder stays)
        for child in Path(path).rglob("*"):
            if child.is_file() and child.name != HANDLED:
                real(child)

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", locked)
        m.setattr(datapack.shutil, "rmtree", partial)
        datapack.DataPack().remove()
    assert not (datapack.folder() / "current.json").exists()
    assert any(datapack.folder().rglob(HANDLED))  # (the locked file is still there)
    assert config.data_file(HANDLED) == shipped()
    assert datapack.DataPack().state() == {"on": True, "date": None, "version": None}
    set_profile_setting(job_apply_home, data_updates=False)
    datapack.DataPack().verify_active()  # (the next start, with the lock gone)
    assert not datapack.folder().exists()
    assert real_rmtree is shutil.rmtree


def test_a_look_that_finds_the_switch_turned_off_meanwhile_installs_nothing(job_apply_home):
    calls = []

    def turns_it_off() -> bool:
        calls.append(1)
        if len(calls) == 2:  # (the check just before installing)
            set_profile_setting(job_apply_home, data_updates=False)
        return False

    release = Release(_pack())
    refresh(release.pack(), filling=turns_it_off)
    assert len(release.urls) == 3 and not (datapack.folder() / "current.json").exists()


def test_a_stored_due_time_far_ahead_is_due_and_stamped_again():
    release = Release(_pack())
    datapack.folder().mkdir(parents=True)
    far = time.time() + 40 * 86400  # (a clock set forward, then put right)
    (datapack.folder() / "checked.json").write_text(json.dumps({"at": far, "next": far + datapack.CHECK_EVERY}),
                                                    encoding="utf-8")
    refresh(release.pack())
    assert len(release.seen) == 3
    stamp = json.loads((datapack.folder() / "checked.json").read_text(encoding="utf-8"))
    assert stamp["next"] < time.time() + datapack.CHECK_EVERY + 5
    # (one a little ahead, within the interval, is kept)
    (datapack.folder() / "checked.json").write_text(json.dumps({"at": 0, "next": time.time() + 3600}), encoding="utf-8")
    refresh(release.pack())
    assert len(release.seen) == 3


def test_a_deeply_nested_manifest_is_refused_not_raised():
    deep = b"[" * 200000 + b"]" * 200000
    with pytest.raises(datapack.PackRefused):
        datapack.validate(_zip([(datapack.MANIFEST, deep), (HANDLED, _yaml())]), HOME_VERSION)


def test_min_plugin_is_never_above_the_real_plugin_json_and_the_real_files_build(tmp_path):
    plugin_json = REPO_ROOT / "plugins" / "job-apply" / ".claude-plugin" / "plugin.json"
    version = json.loads(plugin_json.read_text(encoding="utf-8"))["version"]
    assert not updates.newer(datapack.MIN_PLUGIN, version), (datapack.MIN_PLUGIN, version)
    out = tmp_path / "out"
    assert _build_script().main(["build", "--data", str(REPO_ROOT / "plugins" / "job-apply" / "data"),
                                 "--plugin-json", str(plugin_json), "--sha", "e" * 40, "--time", "1764775812",
                                 "--out", str(out)]) == 0
    datapack.validate((out / "job-apply-data.zip").read_bytes(), version)


def _reason(archive: bytes) -> str:
    with pytest.raises(datapack.PackRefused) as caught:
        datapack.validate(archive, HOME_VERSION)
    return str(caught.value)


def test_each_structural_check_refuses_for_its_own_reason():
    files = {HANDLED: _yaml()}
    manifest = (datapack.MANIFEST, json.dumps(_manifest(files)).encode("utf-8"))
    assert _reason(_zip([manifest, *files.items(), ("never.py", b"x")])) == "a member with a name that isn't expected"
    assert _reason(_zip([manifest, *[(f"m{i}.yaml", b"") for i in range(datapack.MAX_MEMBERS)]])) == "too many members"
    wrong = _manifest(files)
    wrong["files"] = {HANDLED: "a" * 64, "never.py": "a" * 64}
    assert _reason(_built(files=files, manifest=wrong)) == "manifest files"
    wrong["files"] = {HANDLED: "z" * 64}
    assert _reason(_built(files=files, manifest=wrong)) == "manifest file hash"


# ============================================================ E1b: the employer lists and the towns
DATA = REPO_ROOT / "plugins" / "job-apply" / "data"
AT = "@"  # (written apart: no address-shaped text in the source, tests/test_no_personal_data.py)
GOOD = {"name": "Example Board Works", "careers_url": "https://boards.greenhouse.io/exampleboard", "ats": "greenhouse",
        "confidence": "low", "search": {"greenhouse": "exampleboard"}}
PHOENIX = "lists/phoenix-metro.yaml"
VEGAS = "lists/las-vegas.yaml"


class _Plain(yaml.SafeDumper):
    def ignore_aliases(self, data):  # (the same dict twice is written out twice: the desk refuses a file with an alias)
        return True


def _dump(value) -> bytes:
    return yaml.dump(value, Dumper=_Plain, sort_keys=False, allow_unicode=True).encode("utf-8")


def _shipped_yaml(name: str):
    return yaml.safe_load((DATA / name).read_text(encoding="utf-8"))


def _of(files: dict[str, bytes], day="2026-12-03") -> bytes:
    return datapack.pack_bytes(files, sha="a" * 40, time=_epoch(day), plugin=HOME_VERSION)


def _list_pack(*entries, name="lists/tucson.yaml") -> bytes:
    return _of({name: _dump({"companies": list(entries)})})


def _with(file: str, *added, change=None) -> bytes:
    """A pack of the shipped list `file` with `added` entries and `change` (a function of its entries) made."""
    data = _shipped_yaml(file)
    if change:
        change(data["companies"])
    data["companies"] += list(added)
    return _of({file: _dump(data)})


def _entry(entries: list, name: str) -> dict:
    return next(c for c in entries if c["name"] == name)


def _refused(archive: bytes) -> str:
    with pytest.raises(datapack.PackRefused) as caught:
        datapack.validate(archive, HOME_VERSION)
    return str(caught.value)


def _all_data() -> dict[str, bytes]:
    names = [*config.PACK_FIXED, *sorted(f"lists/{p.name}" for p in (DATA / "lists").glob("*.yaml"))]
    return {n: (DATA / n).read_bytes() for n in names}


def test_the_names_a_pack_may_hold_are_one_check_in_config():
    for name in ("desk_handled.yaml", "companies.yaml", "places.yaml", "lists/tucson.yaml",
                 "lists/phoenix-metro.yaml", "lists/a.yaml", "lists/" + "a" * 40 + ".yaml", "lists/console.yaml",
                 "lists/com10.yaml"):
        assert config.pack_member(name), name
    for name in ("question_bank.yaml", "lists/semiconductor-az.yaml", "lists/Tucson.yaml", "lists/-x.yaml",
                 "lists/a.yml", "lists/.yaml", "lists/" + "a" * 41 + ".yaml", "lists/a/b.yaml",
                 "lists/../companies.yaml", "/lists/a.yaml", "lists\\a.yaml", "never.py", "profile.yaml",
                 "templates/profile.example.yaml", "lists/a.yaml\n", "", None, 7,
                 # (names Windows keeps for its devices: a file of one can't be written or read there)
                 "lists/con.yaml", "lists/nul.yaml", "lists/prn.yaml", "lists/aux.yaml", "lists/com1.yaml",
                 "lists/com9.yaml", "lists/lpt1.yaml", "lists/lpt9.yaml"):
        assert not config.pack_member(name), name
    built = _of({"places.yaml": b"x", "lists/b.yaml": b"x", "lists/a.yaml": b"x", "companies.yaml": b"x"})
    with zipfile.ZipFile(io.BytesIO(built)) as zf:  # (the fixed files in their order, then the lists by name)
        assert [i.filename for i in zf.infolist()] == ["manifest.json", "companies.yaml", "places.yaml",
                                                       "lists/a.yaml", "lists/b.yaml"]


@pytest.mark.parametrize("name", ["con", "NUL", "Prn", "aux", "com1", "COM9", "lpt1", "LpT9"])
def test_a_list_named_as_a_windows_device_refuses_the_pack(name):
    """(The security review's 8) Each case: as a member and as a manifest's name, never a file written."""
    member = f"lists/{name}.yaml"
    files = {member: _dump({"companies": [GOOD]})}
    archive = _zip([(datapack.MANIFEST, json.dumps(_manifest(files)).encode("utf-8")), *files.items()])
    with pytest.raises(datapack.PackRefused):
        datapack.validate(archive, HOME_VERSION)
    with pytest.raises(datapack.PackRefused):
        datapack._check_companies(member, files[member], datapack._Reference())


# ------------------------------------------------------------------ A: the common questions never come from a pack
def test_a_pack_holding_the_common_questions_is_refused_and_the_bank_is_always_the_shipped_one(job_apply_home):
    """(The security review's 1, 2 and 6) A pack's question could take a sensitive one with the person's answer, move
    an answer under another question's pattern, or take minutes a label: a new or changed question needs a version."""
    bank = _shipped_yaml("question_bank.yaml")
    bank["questions"].append({"id": "safety", "example": "Will you follow all safety rules?",
                              "ask": "Will you follow all safety rules?", "kind": "choice", "choices": ["Yes", "No"],
                              "match": "safety rules|felony|convicted|clearance|veteran"})
    files = {"question_bank.yaml": _dump(bank), HANDLED: _yaml()}
    archive = _zip([(datapack.MANIFEST, json.dumps(_manifest(files)).encode("utf-8")), *files.items()])
    assert _refused(archive) == "a member with a name that isn't expected"
    refresh(Release(archive).pack())
    assert not (datapack.folder() / "current.json").exists()
    # one on disk all the same (put there by an older version's pack): never read, and the next start removes it
    shipped_bank = config.question_bank()
    install(_pack())
    base = datapack.folder() / _current()["version"]
    (base / "question_bank.yaml").write_bytes(files["question_bank.yaml"])
    manifest = json.loads((base / datapack.MANIFEST).read_text(encoding="utf-8"))
    manifest["files"]["question_bank.yaml"] = hashlib.sha256(files["question_bank.yaml"]).hexdigest()
    (base / datapack.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    config._pack_cache.clear()
    assert config.handled_employers() == {"example fab", "sample foundry"}  # (the pack is in use)
    assert config.data_file("question_bank.yaml") == config.QUESTION_BANK
    assert config.question_bank() == shipped_bank and "safety" not in {q["id"] for q in config.question_bank()}
    datapack.DataPack().verify_active()
    assert not datapack.folder().exists()


def test_the_pack_files_never_include_the_common_questions():
    assert "question_bank.yaml" not in config.PACK_FIXED and not config.pack_member("question_bank.yaml")
    assert not hasattr(datapack, "_check_bank") and not hasattr(config, "NOT_BANK_LABELS")
    flow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "data-pack.yml").read_text(encoding="utf-8"))
    assert not any("question_bank" in p or p == "plugins/job-apply/data/**" for p in flow[True]["push"]["paths"])


# ------------------------------------------------------------------ the employer lists
def test_a_pack_with_new_lists_and_employers_is_used_and_the_shipped_lists_stay(job_apply_home):
    from job_apply import search

    chips = {**GOOD, "name": "Example Chip Works", "careers_url": "https://jobs.lever.co/examplechip", "ats": "lever",
             "search": {"lever": "examplechip"}}
    semiconductor = _shipped_yaml("companies.yaml")
    semiconductor["companies"].append(chips)
    tucson = {**GOOD, "name": "Tucson Example Board"}
    install(_of({"companies.yaml": _dump(semiconductor), "lists/tucson.yaml": _dump({"companies": [tucson]})}))
    lists = search.employer_lists()
    assert list(lists) == ["semiconductor-az", "las-vegas", "phoenix-metro", "tucson"]
    folder = datapack.folder() / "2026.1203.153012"
    assert lists["semiconductor-az"] == folder / "companies.yaml"
    assert lists["tucson"] == folder / "lists" / "tucson.yaml"
    # (the pack holds no las-vegas: the shipped one stays)
    assert lists["las-vegas"] == config.PLUGIN_ROOT / "data" / "lists" / "las-vegas.yaml"
    assert lists["phoenix-metro"] == config.PLUGIN_ROOT / "data" / "lists" / "phoenix-metro.yaml"
    assert search.load_companies()[-1]["name"] == "Example Chip Works"
    assert search.employer_lists(shipped=True) == {
        "semiconductor-az": DATA / "companies.yaml", "las-vegas": DATA / "lists" / "las-vegas.yaml",
        "phoenix-metro": DATA / "lists" / "phoenix-metro.yaml"}
    own = {"lists": ["tucson"], "companies": [{"name": "My Own Employer", "careers_url": "https://example.com/jobs"}]}
    (config.home() / "companies.yaml").write_text(yaml.safe_dump(own), encoding="utf-8")
    names = [c["name"] for c in search.load_companies()]
    assert names == ["My Own Employer", "Tucson Example Board"]  # (theirs first, then the list's)
    assert [c["name"] for c in search.load_companies(shipped=True)] == ["My Own Employer"]  # (a pack's list left out)
    # a shipped list is never taken away by a pack: a person's own file naming one still searches it
    (config.home() / "companies.yaml").write_text(yaml.safe_dump({"lists": ["phoenix-metro"], "companies": []}),
                                                  encoding="utf-8")
    assert len(search.load_companies()) > 30


def test_a_list_entry_outside_its_schema_refuses_the_pack():
    def with_(**over):
        return {**GOOD, **over}

    deep = {"a": {"b": {"c": {"d": 1}}}}
    bad = {
        "password_site": with_(password_site="workday"), "domains": with_(domains=["x.com"]),
        "ats_domains": with_(ats_domains=["x.com"]), "http": with_(careers_url="http://boards.greenhouse.io/x"),
        "two kinds": with_(search={"greenhouse": "x", "lever": "y"}), "unknown kind": with_(search={"nosuchkind": "x"}),
        "no kind": with_(search={}), "4 deep": with_(search={"greenhouse": deep}),
        "a mapping for a token": with_(search={"greenhouse": {"a": 1}}),
        "301 characters": with_(search={"greenhouse": "x" * 301}),
        "both": with_(no_search="no way to search"), "no name": {k: v for k, v in GOOD.items() if k != "name"},
        "one letter": with_(name="X"), "two letters and a digit": with_(name="E1"),
        "81 characters": with_(name="a" * 81), "control character": with_(name="Example​Board"),
        "unknown system": with_(ats="skynet"), "unknown confidence": with_(confidence="sure"),
        "url over 300": with_(careers_url="https://boards.greenhouse.io/" + "a" * 300),
        "list too long": with_(search={"greenhouse": list(range(21))}),
        "mapping too big": with_(search={"greenhouse": {f"k{i}": 1 for i in range(11)}}),
        "key with a space": with_(search={"greenhouse": {"a b": 1}}), "empty value": with_(search={"greenhouse": None}),
        "nan": with_(search={"greenhouse": {"a": float("nan")}}),
        "az_sites over 200": with_(az_sites="x" * 201), "nothing to say about search": {
            k: v for k, v in GOOD.items() if k != "search"},
        "az_sites with an address": with_(az_sites="Phoenix, see evil.com"),
        "no_search with an address": {**{k: v for k, v in GOOD.items() if k != "search"},
                                      "no_search": "Search it at https://evil.com/ instead"},
        "a field of a kind it doesn't read": with_(search={"oracle": {"host": "abcd.fa.us2.oraclecloud.com",
                                                                      "site": "CX_1", "url": "https://x.com/"}}),
        "a field it needs missing": with_(search={"oracle": {"host": "abcd.fa.us2.oraclecloud.com"}}),
    }
    for why, entry in bad.items():
        assert _refused(_list_pack(entry)), why
    assert _refused(_list_pack(GOOD, with_(name="EXAMPLE board works"))) == "an employer is listed twice"
    assert "other keys" in _refused(_of({"lists/tucson.yaml": _dump({"companies": [GOOD], "lists": ["x"]})}))
    assert "wrong number" in _refused(_of({"lists/tucson.yaml": _dump({"companies": []})}))
    assert "wrong number" in _refused(_list_pack(*[with_(name=f"Example Board {chr(97 + i % 26)}{i}x")
                                                   for i in range(401)]))
    second = with_(name="Second Example Board", search={"greenhouse": "secondexample"}, az_sites="Tucson (St. Mary's)")
    datapack.validate(_list_pack(GOOD, second), HOME_VERSION)


@pytest.mark.parametrize("host", ["careers.newco.com", "evil.wd1.myworkdayjobs.com", "x.icims.com",
                                  "myhiring.evil.example", "10.0.0.1", "localhost", "a.local", "a.internal",
                                  "www.linkedin.com", "jobs.example.test", "x.arpa", "2130706433",
                                  "x.wd1.myworkday.com"])
def test_a_pack_never_names_a_new_own_site_or_a_new_host_where_a_password_goes(host):
    """Not as an employer's own address, and not in a search either (where a request's host is made from the text)."""
    careers = {"name": "Newco Example", "careers_url": f"https://{host}/jobs", "ats": "custom", "confidence": "low",
               "no_search": "none"}
    assert _refused(_list_pack(careers))
    for search in ({"jibe": host}, {"workday": f"https://{host}/External"}, {"eightfold": {"host": host,
                                                                                          "domain": "newco.com"}},
                   {"greenhouse": [f"//{host}/x"]}, {"phenom": {"host": host}}, {"csod": f"https://{host}/x"}):
        entry = {**GOOD, "search": search}
        assert _refused(_list_pack(entry)), (host, search)


@pytest.mark.parametrize("address", ["https://boards.greenhouse.io" + AT + "evil.com/x", "https://boards.greenhouse.io:8443/x",
                                     "HTTPS://boards.greenhouse.io/x", "ftp://boards.greenhouse.io/x",
                                     "https://boards.greenhouse.io\\" + AT + "evil.com/", "https://boards.greenhouse.io./x",
                                     "https://[::1]/x", "https://boards.greenhouse.io.evil.com/x",
                                     "https://evil.com/boards.greenhouse.io", "https://Boards.greenhouse.io/x",
                                     "https://boards.greenhouse.io/a/../b", "https://boards.greenhouse.io/a%2f..%2fb",
                                     "https://boards.greenhouse.io/a b", "https://boards.greenhouse.io/{x}"])
def test_an_address_with_a_user_name_a_port_or_a_look_alike_host_is_refused(address):
    entry = {**GOOD, "careers_url": address}
    assert _refused(_list_pack(entry))
    assert _refused(_list_pack({**GOOD, "search": {"greenhouse": address}}))
    assert _refused(_list_pack({**GOOD, "search": {"csod": address}}))


def test_a_new_employer_on_a_shared_system_without_a_password_is_taken():
    datapack.validate(_list_pack(GOOD), HOME_VERSION)
    lever = {"name": "Example Lever Works", "careers_url": "https://jobs.lever.co/exampleco", "ats": "lever",
             "confidence": "low", "search": {"lever": "exampleco"}}
    smart = {"name": "Example Smart Works", "careers_url": "https://careers.smartrecruiters.com/ExampleCo",
             "ats": "smartrecruiters", "confidence": "high", "search": {"smartrecruiters": "ExampleCo"},
             "az_sites": "Tucson"}
    oracle = {"name": "Example Oracle Works", "careers_url": "https://abcd.fa.us2.oraclecloud.com/hcmUI/x",
              "ats": "oracle_hcm", "confidence": "low", "search": {"oracle": {"host": "abcd.fa.us2.oraclecloud.com",
                                                                          "site": "CX_1"}}}
    paycom = {"name": "Example Paycom Works", "ats": "paycom", "confidence": "low",
              "careers_url": "https://www.paycomonline.net/v4/ats/web.php/portal/0123456789ABCDEF/career-page",
              "search": {"paycom": "0123456789ABCDEF"}}
    datapack.validate(_list_pack(lever, smart, oracle, paycom), HOME_VERSION)


# ------------------------------------------------------------------ B: an employer's name is bound to its hosts
def test_an_installed_employer_never_moves_to_another_employers_site_or_system():
    """(The security review's 4) Grant Thornton (gt.com's mail) re-pointed at Applied Materials' Workday tenant, in its
    own list or in another; or given another's host, system or search kind."""
    amat = _entry(_shipped_yaml("companies.yaml")["companies"], "Applied Materials")

    def grant(**over):
        return lambda entries: _entry(entries, "Grant Thornton").update(over)

    to_amat = dict(careers_url=amat["careers_url"], ats="workday", search={"workday": amat["search"]["workday"]})
    assert "job system changed" in _refused(_with(PHOENIX, change=grant(**to_amat)))
    assert "site its installed entry doesn't" in _refused(_with(PHOENIX, change=grant(
        search={"oracle": {"host": "edbz.fa.us2.oraclecloud.com", "site": "CX_1"}})))  # (Texas Instruments' tenant)
    assert "site its installed entry doesn't" in _refused(_with(PHOENIX, change=grant(
        careers_url="https://careers.ti.com/en/sites/CX")))
    assert "kind" in _refused(_with(PHOENIX, change=grant(search={"phenom": {"host": "ehzq.fa.us2.oraclecloud.com"}})))
    assert "another list" in _refused(_list_pack({**_entry(_shipped_yaml(PHOENIX)["companies"], "Grant Thornton"),
                                                  **to_amat}))
    # Onto's Workday is on a host many tenants share: its tenant is bound too
    assert "Workday site" in _refused(_with("companies.yaml", change=lambda e: _entry(e, "Onto Innovation").update(
        search={"workday": "https://wd1.myworkdaysite.com/recruiting/othertenant/Careers"})))
    # IGT's address is SuccessFactors' (no mail sender of its own): its search's own host as its address would add one
    assert "mail sender" in _refused(_with(VEGAS, change=lambda e: _entry(e, "IGT (Everi)").update(
        careers_url="https://jobs.igt.com/")))
    # another installed employer's board: the lists keep the first of two that search one board (GoDaddy's would go)
    assert "board" in _refused(_with("companies.yaml", change=lambda e: _entry(e, "ASM (ASM America)").update(
        search={"greenhouse": "GoDaddy"})))
    # (its own sites, another way round, and a site dropped, are taken)
    datapack.validate(_with(PHOENIX, change=grant(careers_url="https://ehzq.fa.us2.oraclecloud.com/hcmUI/x")),
                      HOME_VERSION)

    def no_search(entries):
        csn = _entry(entries, "College of Southern Nevada")
        del csn["search"]
        csn["no_search"] = "Read with UNLV's board"

    datapack.validate(_with(VEGAS, change=no_search), HOME_VERSION)


def test_a_new_employer_never_takes_an_installed_ones_site_name_or_board():
    lam = _entry(_shipped_yaml("companies.yaml")["companies"], "Lam Research")
    # (an installed employer's own site, as the review's probe, and with the system that site's address says)
    assert _refused(_list_pack({**GOOD, "name": "Example Lam Copy", "careers_url": lam["careers_url"]}))
    assert "isn't a job system's" in _refused(_list_pack({**lam, "name": "Lam Research Tucson", "ats": "custom"}))
    assert "isn't a job system's" in _refused(_list_pack({**lam, "name": "Lam Research Tucson"}))
    # an installed employer's tenant on a shared system (Texas Instruments' Oracle), or its board on a shared host
    ti = {"name": "Example TI Copy", "careers_url": "https://edbz.fa.us2.oraclecloud.com/hcmUI/x", "ats": "oracle_hcm",
          "confidence": "low", "search": {"oracle": {"host": "edbz.fa.us2.oraclecloud.com", "site": "CX"}}}
    assert "own site" in _refused(_list_pack(ti))
    for token in ("asm", "ASM"):
        assert "board" in _refused(_with("companies.yaml", {**GOOD, "name": "Example ASM Copy",
                                                            "search": {"greenhouse": token}}))
    # an installed employer's other name, or a name of its own given another way
    for name in ("AMAT", "Pinnacle West", "applied materials", "Applied  Materials!"):
        assert _refused(_list_pack({**GOOD, "name": name})), name
    # a system with a saved password, a job board, a system the address doesn't say
    assert _refused(_list_pack({**GOOD, "search": {"icims": "careers-example"}}))
    assert _refused(_list_pack({**GOOD, "search": {"applicantstack": "example"}}))
    assert _refused(_list_pack({**GOOD, "ats": "workday"}))
    assert _refused(_list_pack({**GOOD, "careers_url": "https://www.linkedin.com/company/x", "ats": "linkedin"}))


def test_a_pack_never_adds_a_mail_domain_an_alias_or_a_related_name():
    def change(file, who, **over):
        data = _shipped_yaml(file)
        entry = _entry(data["companies"], who)
        for key, value in over.items():
            entry[key] = entry.get(key, []) + value
        return _of({file: _dump(data)})

    assert "mail domain" in _refused(change(PHOENIX, "Grant Thornton", mail_domains=["gt-mail.example.com"]))
    assert "aliases" in _refused(change(PHOENIX, "Arizona Public Service", aliases=["Pinnacle West"]))
    assert "related" in _refused(change(PHOENIX, "Arizona Public Service", related=["Some Parent Co"]))
    assert "mail domain" in _refused(change("companies.yaml", "Applied Materials", mail_domains=["amat.com"]))
    # a new employer has none to name
    for key, value in (("mail_domains", ["example.com"]), ("aliases", ["Example"]), ("related", ["Example Parent"]),
                       ("aliases", [])):
        assert _refused(_list_pack({**GOOD, key: value}))
    assert _refused(_list_pack({**GOOD, "aliases": "Example"}))
    # the same ones as shipped (any case, spaces) are taken, and the shipped lists as a whole
    data = _shipped_yaml(PHOENIX)
    entry = _entry(data["companies"], "Grant Thornton")
    entry["mail_domains"] = [d.upper() + " " for d in entry["mail_domains"]]
    datapack.validate(_of({PHOENIX: _dump(data)}), HOME_VERSION)


def _every_sender(company_hosts: list[tuple[str, set[str]]]) -> dict[tuple[str, str], set[str]]:
    from job_apply import pipeline

    return {(name, ",".join(sorted(hosts))): pipeline._employer_mail_domains(name, hosts)
            for name, hosts in company_hosts}


def test_a_valid_pack_never_adds_an_employers_mail_sender(job_apply_home):
    """(The security review's 4) For every employer, and every host its job's page may be on, the mail domains a code
    is taken from with a hostile but valid pack in use are some of those without it. The pack drops two of the three
    employers that search NSHE's Workday (so it reads as UNLV's alone), moves sites, and adds new employers."""
    reference = datapack._Reference()
    cases = [(e.entry["name"], hosts) for e in reference.employers.values()
             for hosts in ({h} for h in sorted(e.hosts))] + [
        (e.entry["name"], set(e.hosts)) for e in reference.employers.values()] + [
        ("Example Board Works", {"boards.greenhouse.io"}), ("Example Oracle Works", {"abcd.fa.us2.oraclecloud.com"})]
    before = _every_sender(cases)

    def drop_nshe(entries):
        for name in ("College of Southern Nevada", "Nevada State University"):
            entry = _entry(entries, name)
            del entry["search"]
            entry["no_search"] = "Read with UNLV's board"

    oracle = {"name": "Example Oracle Works", "careers_url": "https://abcd.fa.us2.oraclecloud.com/hcmUI/x",
              "ats": "oracle_hcm", "confidence": "low", "search": {"oracle": {"host": "abcd.fa.us2.oraclecloud.com",
                                                                          "site": "CX_1"}}}
    vegas = _shipped_yaml(VEGAS)
    drop_nshe(vegas["companies"])
    vegas["companies"] += [GOOD, oracle]
    phoenix = _shipped_yaml(PHOENIX)
    _entry(phoenix["companies"], "Grant Thornton")["careers_url"] = "https://ehzq.fa.us2.oraclecloud.com/hcmUI/x"
    install(_of({VEGAS: _dump(vegas), PHOENIX: _dump(phoenix)}))
    from job_apply import search

    assert any(c["name"] == "Example Oracle Works" for c in search.every_employer())  # (the pack is in use)
    after = _every_sender(cases)
    for case, senders in after.items():
        assert senders <= before[case], (case, senders - before[case])


# ------------------------------------------------------------------ C: every installed employer stays
def test_a_pack_never_removes_or_renames_an_installed_employer():
    """(The security review's 5) A list file the plugin ships holds every employer it had, by the same name, with its
    other names; never one of them in another file. It may add employers and lists."""
    assert "leaves out" in _refused(_of({"companies.yaml": _dump({"companies": [GOOD]})}))
    assert "leaves out" in _refused(_list_pack(GOOD, name=PHOENIX))  # (a list in a shipped one's place)
    assert "leaves out" in _refused(_with("companies.yaml", change=lambda e: e.pop(0)))
    assert "leaves out" in _refused(_with("companies.yaml", change=lambda e: e[0].update(name="Example Chip Works")))
    assert "aliases" in _refused(_with("companies.yaml",
                                       change=lambda e: _entry(e, "Applied Materials").pop("aliases")))
    assert "related" in _refused(_with("companies.yaml", change=lambda e: _entry(e, "Onto Innovation").pop("related")))
    assert "another list" in _refused(_list_pack(_entry(_shipped_yaml(PHOENIX)["companies"], "Arizona Public Service")))
    # (the order changed, an employer and a list added: taken)
    datapack.validate(_with("companies.yaml", GOOD, change=lambda e: e.reverse()), HOME_VERSION)
    datapack.validate(_of({PHOENIX: _dump(_shipped_yaml(PHOENIX)), "lists/tucson.yaml": _dump({"companies": [GOOD]})}),
                      HOME_VERSION)


# ------------------------------------------------------------------ D: each kind's fields as its searcher uses them
@pytest.mark.parametrize("token", ["localhost/x", "2130706433/x", "0x7f000001/x", "metadata/computeMetadata",
                                   "intranet/x", "", "a.b", "a" + AT + "b", "a%2fb", "a b", "-a", "A", "x:80",
                                   "a" * 64])
@pytest.mark.parametrize("kind", ["applicantstack", "icims"])
def test_a_token_made_into_a_host_is_one_label(kind, token):
    """(The security review's 3) https://{token}.applicantstack.com and https://{token}.icims.com: anything but one
    lower-case host label could send the request elsewhere."""
    with pytest.raises(datapack.PackRefused):
        datapack._check_block(kind, token)
    assert _refused(_with("companies.yaml", change=lambda e: _entry(
        e, "SCREEN SPE USA" if kind == "applicantstack" else "Daifuku America")["search"].update({kind: token})))


@pytest.mark.parametrize("kind", ["jibe", "talemetry", "successfactors", "rmk", "workday", "phenom", "randstad"])
def test_a_list_where_a_kind_takes_one_host_or_address_is_refused(kind):
    with pytest.raises(datapack.PackRefused):
        datapack._check_block(kind, ["localhost"])
    assert _refused(_list_pack({**GOOD, "search": {kind: ["localhost"]}}))


@pytest.mark.parametrize("search", [
    {"jibe": "intranet"}, {"jibe": "localhost:8080"}, {"jibe": "metadata"}, {"jibe": "2130706433"},
    {"jibe": "jobs.uhsinc.com" + AT + "evil.com"}, {"workday": "tenant"},
    {"eightfold": {"host": "intranet", "domain": "x.com"}}, {"eightfold": {"host": "x.eightfold.ai", "domain": "a/b"}},
    {"phenom": {"host": "localhost"}}, {"greenhouse": "a/../../b?x=1"}, {"greenhouse": "evil.com/x"},
    {"greenhouse": "x" + AT + "evil.com"}, {"applicantstack": "evil.example.com"}, {"lever": "a:b"},
    {"lever": "a?mode=x"}, {"lever": "a#b"}, {"smartrecruiters": "a/b"}, {"jobvite": "../x"}, {"paycom": "a%2f"},
    {"neogov": "{agency}"}, {"neogov": {"agency": "a b", "place": "Phoenix, AZ"}},
    {"neogov": {"agency": "ab", "place": "Phoenix, AZ; evil.com/x"}},
    {"oracle": {"host": "x.fa.us2.oraclecloud.com", "site": "https://evil.com/x"}},
    {"oracle": {"host": "x.fa.us2.oraclecloud.com", "site": "CX_1,limit=999"}},
    {"oracle": {"host": "x.fa.us2.oraclecloud.com", "site": "../CX"}},
    {"oracle": {"host": "x.fa.us2.oraclecloud.com", "site": "CX 1"}},
    {"sfclassic": {"site": "https://career8.successfactors.com", "company": "amkor&career_ns=x"}},
    {"sfclassic": {"site": "https://career8.successfactors.com", "company": "a/b"}},
    {"kpmg": ["Phoenix, AZ", "see evil.com now"]}, {"mcloud": {"company": "companies/..%2f"}},
    {"mcloud": "other/123"}, {"amazon": {"radius": "50km&x=1"}}, {"amazon": {"latitude": 1e9}},
    {"taleo": {"host": "ccsd.taleo.net", "portal": "12a"}}, {"talentbrew": {"host": "x.com", "org": "35300"}},
    {"avature": {"url": "https://x.avature.net/c", "state_field": 1, "states": {"ZZ": 1}}},
    {"phenom": {"host": "careers.example.com", "lang": "en/../x"}},
    {"sitecore": {"url": "https://x.com/", "api": "//x"}},
    {"google_careers": {"location": "Henderson?x=1"}}, {"careerpages": {"url": "https://x.com", "state": "Arizona"}},
])
def test_a_searchs_text_is_what_its_kind_takes(search):
    """A job system's token goes into a request's path, query or host name: only what its kind's searcher can take
    whole; a field a host is made from is a host."""
    kind = next(iter(search))
    with pytest.raises(datapack.PackRefused):
        datapack._check_block(kind, search[kind])
    assert _refused(_list_pack({**GOOD, "search": search}))


def test_each_kind_takes_the_shapes_its_searcher_reads():
    ok = [("greenhouse", "exampleboard"), ("lever", "example-co_1"), ("icims", "careers-example"),
          ("mcloud", {"company": "companies/676b1209-7c4c-4a96-8991-69f52e2705a1"}),
          ("google_careers", {"location": "Henderson, NV, USA"}), ("kpmg", ["Phoenix, AZ", "St. Louis, MO"]),
          ("amazon", {"loc_query": "Phoenix, AZ, USA", "latitude": 33.44, "longitude": -112.07, "radius": "50km"}),
          ("oracle", {"host": "abcd.fa.us2.oraclecloud.com", "site": "CX_1"}),
          ("avature", {"url": "https://apply.deloitte.com/en_US/careers/SearchJobs", "state_field": 9336,
                       "states": {"AZ": 690346}}),
          ("sitecore", {"url": "https://www.asml.com/en/careers/find-your-job?query={query}"}),
          ("neogov", {"agency": "clarkcounty", "place": "Clark County, NV"})]
    for kind, block in ok:
        datapack._check_block(kind, block)
    assert datapack._check_block("icims", "careers-example") == {"careers-example.icims.com"}
    assert datapack._check_block("eightfold", {"host": "x.eightfold.ai", "domain": "example.com"}) == {"x.eightfold.ai"}


def _readers_source(rule) -> str:
    import inspect

    from job_apply import search

    return "\n".join(inspect.getsource(getattr(search, name)) for name in rule.readers)


def test_the_validators_table_names_every_kind_and_every_field_the_searchers_read():
    """search.SEARCH_RULES is the one table: every kind search_companies or the browser runs has a rule, each rule's
    readers are the functions that read a block (every function here with a `cfg` is one), and every field they read
    is in the rule."""
    import inspect

    from job_apply import search

    assert set(search.SEARCH_RULES) == set(search.SEARCHERS) | search.BROWSER_SEARCHES
    readers = {name for rule in search.SEARCH_RULES.values() for name in rule.readers}
    takes_a_block = {name for name, fn in vars(search).items() if inspect.isfunction(fn)
                     and fn.__module__ == search.__name__ and "cfg" in inspect.signature(fn).parameters}
    assert takes_a_block == readers, takes_a_block ^ readers
    for kind, fn in search.SEARCHERS.items():
        assert fn.__name__ in search.SEARCH_RULES[kind].readers, kind
    read = re.compile(r"\b(?:cfg|conf)\s*(?:\[\s*[\"'](\w+)[\"']\s*\]|\.get\(\s*[\"'](\w+)[\"'])")
    for kind, rule in search.SEARCH_RULES.items():
        fields = {a or b for a, b in read.findall(_readers_source(rule))}
        assert fields <= {name for name, _ in rule.fields}, (kind, fields)
        if fields:
            assert rule.fields, kind
        kinds = {k for _, k in rule.fields} | {rule.text, rule.many} - {None}
        assert kinds <= set(datapack._FIELD_TEXT) | {"url", "query_url", "host", "label", "domain", "whole", "number",
                                                    "state", "states"}, kind


def test_every_request_a_searcher_makes_for_a_shipped_list_goes_to_a_host_the_validator_names(monkeypatch):
    """Each searcher run on each shipped employer (no network: a transport that records and answers 404): the host of
    every request it makes is one datapack._check_block names for that block; the browser's searches' pages too."""
    from job_apply import search

    monkeypatch.setattr(search, "RETRY_DELAY", 0)
    reference = datapack._Reference()
    seen: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(404, text="")

    pages = {"sitecore": lambda c: search.sitecore_page_url(c, "x"), "icims": lambda c: search.icims_page_url(c, "x"),
             "paycom": search.paycom_page_url, "ukg": search.ukg_board_url, "sfclassic": search.sfclassic_page_url,
             "infor": lambda c: c["url"], "rmk": lambda c: str(c["url"] if isinstance(c, dict) else c)}
    assert set(pages) == search.BROWSER_SEARCHES
    ran = set()
    for installed in reference.employers.values():
        if installed.kind is None:
            continue
        block = installed.entry["search"][installed.kind]
        allowed = datapack._check_block(installed.kind, block)
        seen.clear()
        if installed.kind in pages:
            seen.append(httpx.URL(pages[installed.kind](block)).host)
        else:
            async def go(kind=installed.kind, block=block):
                async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as client:
                    with contextlib.suppress(Exception):
                        await search.SEARCHERS[kind](client, block, "technician", 5, [])
            run(go())
        assert seen and set(seen) <= allowed, (installed.entry["name"], set(seen) - allowed)
        ran.add(installed.kind)
    assert ran == set(search.SEARCH_RULES)  # (every kind the shipped lists use: each was run)


# ------------------------------------------------------------------ E: the sitecore address is never a format string
@pytest.mark.parametrize("url", ["https://www.asml.com/{query:>1999999999}", "https://www.asml.com/{query.__class__}",
                                 "https://www.asml.com/{0}", "https://www.asml.com/{query}}", "https://www.asml.com/{",
                                 "https://www.asml.com/{query!r}"])
def test_a_sitecore_address_holds_no_brace_but_its_query(url):
    """(The security review's 7)"""
    assert _refused(_with("companies.yaml", change=lambda e: _entry(e, "ASML")["search"]["sitecore"].update(url=url)))
    for kind in ("workday", "csod"):  # (and in no other address)
        assert _refused(_list_pack({**GOOD, "search": {kind: "https://boards.greenhouse.io/{query}"}}))


def test_the_sitecore_searcher_puts_the_words_in_as_text():
    from job_apply import search

    start = time.perf_counter()
    page = search.sitecore_page_url({"url": "https://www.asml.com/x?q={query:>99999999}&p={query.__class__}"}, "a b")
    assert time.perf_counter() - start < 1 and len(page) < 200
    assert page == "https://www.asml.com/x?q={query:>99999999}&p={query.__class__}"
    assert search.sitecore_page_url({"url": "https://www.asml.com/f?query={query}"}, "field service") == (
        "https://www.asml.com/f?query=field%20service")


# ------------------------------------------------------------------ F: YAML that hides a key, a pack kept from before
@pytest.mark.parametrize("body", [
    b"AZ: {<<: {towns: {Ab: [33.0, -112.0]}}}\n",
    b"AZ: {towns: {Ab: [33.0, -112.0]}}\nAZ: {towns: {Cd: [33.0, -112.0]}}\n",
    b"AZ: {towns: {Ab: [33.0, -112.0], Ab: [34.0, -112.0]}}\n",
    b"AZ: {towns: {Ab: [33.0, -112.0]}, towns: {Cd: [33.0, -112.0]}}\n",
], ids=["merge key", "a state twice", "a town twice", "towns twice"])
def test_a_merge_key_or_a_key_twice_refuses_the_pack(body):
    assert "can't be read" in _refused(_of({"places.yaml": body}))


def test_a_list_with_a_key_twice_or_a_merge_key_is_refused():
    one = _dump({"companies": [GOOD]}).decode("utf-8")
    twice = one.replace("  ats: greenhouse\n", "  ats: greenhouse\n  ats: workday\n")
    assert twice != one and "can't be read" in _refused(_of({"lists/tucson.yaml": twice.encode()}))
    merged = "companies:\n- <<: {name: Example Board Works}\n" + "".join(
        f"  {k}: {json.dumps(v)}\n" for k, v in GOOD.items() if k != "name")
    assert "can't be read" in _refused(_of({"lists/tucson.yaml": merged.encode()}))
    datapack.validate(_of({"lists/tucson.yaml": one.encode()}), HOME_VERSION)
    assert "can't be read" in _refused(_built(files={HANDLED: b"employers: [Example Fab]\nemployers: [Other]\n"}))


def test_a_pack_an_older_schema_took_is_removed_at_start(job_apply_home):
    """(The security review's 8) A pack on disk whose files match its manifest but that this version refuses (written
    there by an older version, or valid only against older shipped lists) is removed when the desk starts."""
    install(_of({"lists/tucson.yaml": _dump({"companies": [GOOD]})}))
    pack = datapack.DataPack()
    pack.verify_active()
    assert (datapack.folder() / "current.json").exists()  # (valid: kept)
    base = datapack.folder() / _current()["version"]
    hostile = _dump({"companies": [{**GOOD, "search": {"icims": "localhost/x"}}]})
    (base / "lists" / "tucson.yaml").write_bytes(hostile)
    manifest = json.loads((base / datapack.MANIFEST).read_text(encoding="utf-8"))
    manifest["files"]["lists/tucson.yaml"] = hashlib.sha256(hostile).hexdigest()
    (base / datapack.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    config._pack_cache.clear()
    from job_apply import search

    assert "tucson" in search.employer_lists()  # (until the start's check)
    pack.verify_active()
    assert not datapack.folder().exists() and "tucson" not in search.employer_lists()


def test_a_pack_valid_only_against_older_shipped_lists_is_removed_at_start(job_apply_home, monkeypatch, tmp_path):
    """The installed lists changed under a pack (the person updated the plugin): an employer it now ships that the
    pack's file leaves out, so the pack goes."""
    install(_of({PHOENIX: _dump(_shipped_yaml(PHOENIX))}))
    root = tmp_path / "plugin"
    shutil.copytree(config.PLUGIN_ROOT / "data", root / "data")
    newer = _shipped_yaml(PHOENIX)
    newer["companies"].append({**GOOD, "name": "Example Newly Shipped"})
    (root / "data" / "lists" / "phoenix-metro.yaml").write_text(yaml.safe_dump(newer), encoding="utf-8")
    monkeypatch.setattr(config, "PLUGIN_ROOT", root)
    datapack.DataPack().verify_active()
    assert not datapack.folder().exists()


# ------------------------------------------------------------------ the towns
def test_towns_outside_their_schema_refuse_the_pack():
    good = {"AZ": {"towns": {"Examplewood": [33.5, -112.0], "Sampleton": [33.6, -112.1]}, "needs_state": ["Sampleton"]}}

    def places(value) -> bytes:
        return _of({"places.yaml": _dump(value)})

    datapack.validate(places(good), HOME_VERSION)
    towns = good["AZ"]["towns"]
    bad = {
        "not a state": {"ZZ": {"towns": towns}}, "lower case state": {"az": {"towns": towns}},
        "latitude 95": {"AZ": {"towns": {"Examplewood": [95, -112.0]}}},
        "latitude 10": {"AZ": {"towns": {"Examplewood": [10, -112.0]}}},
        "longitude 10": {"AZ": {"towns": {"Examplewood": [33.5, 10.0]}}},
        "a bool": {"AZ": {"towns": {"Examplewood": [True, -112.0]}}},
        "a string": {"AZ": {"towns": {"Examplewood": ["33.5", -112.0]}}},
        "three numbers": {"AZ": {"towns": {"Examplewood": [33.5, -112.0, 1]}}},
        "nan": {"AZ": {"towns": {"Examplewood": [float("nan"), -112.0]}}},
        "needs_state not in towns": {"AZ": {"towns": towns, "needs_state": ["Nowhere"]}},
        "needs_state not a list": {"AZ": {"towns": towns, "needs_state": "Sampleton"}},
        "another key": {"AZ": {"towns": towns, "zip": 1}}, "no towns": {"AZ": {"needs_state": []}},
        "empty towns": {"AZ": {"towns": {}}}, "a one-letter town": {"AZ": {"towns": {"X": [33.5, -112.0]}}},
        "a number as a town": {"AZ": {"towns": {1234: [33.5, -112.0]}}}, "nothing": {},
        "a state that isn't a mapping": {"AZ": ["towns"]},
        "3001 towns in a state": {"AZ": {"towns": {f"Town {i}": [33.5, -112.0] for i in range(3001)}}},
        "5001 towns": {"AZ": {"towns": {f"Town {i}": [33.5, -112.0] for i in range(2501)}},
                       "NV": {"towns": {f"Place {i}": [36.0, -115.0] for i in range(2500)}},
                       "CA": {"towns": {"Example": [36.0, -115.0]}}},
    }
    for why, value in bad.items():
        assert _refused(places(value)), why
    assert _refused(_of({"places.yaml": b"[1, 2"}))
    assert _refused(_of({"places.yaml": b"AZ: !!python/object:os.system {}\n"}))
    assert _refused(_of({"places.yaml": b"AZ: {towns: {Ab: [1e400, -112.0]}}\n"}))


# ------------------------------------------------------------------ what the desk reads
def test_the_places_follow_the_pack_and_go_back_when_it_is_removed(job_apply_home):
    from job_apply import places

    assert "examplewood" not in places.known()
    shipped_towns = len(places.known())
    town_file = _shipped_yaml("places.yaml")
    town_file["AZ"]["towns"]["Examplewood"] = [33.5, -112.0]
    install(_of({"places.yaml": _dump(town_file)}))
    assert "examplewood" in places.known() and len(places.known()) == shipped_towns + 1  # (no restart)
    assert "examplewood" in places.national()[("AZ", "examplewood")].name.lower()
    assert places.read("Examplewood, AZ") is not None
    datapack.DataPack().remove()
    assert "examplewood" not in places.known() and len(places.known()) == shipped_towns
    assert ("AZ", "examplewood") not in places.national()


def test_a_switch_turned_off_in_the_profile_means_the_shipped_lists_and_towns(job_apply_home):
    from job_apply import places, search

    towns = _shipped_yaml("places.yaml")
    towns["AZ"]["towns"]["Examplewood"] = [33.5, -112.0]
    install(_of({"places.yaml": _dump(towns), "lists/tucson.yaml": _dump({"companies": [GOOD]})}))
    assert "tucson" in search.employer_lists() and "examplewood" in places.known()
    set_profile_setting(job_apply_home, data_updates=False)
    assert "tucson" not in search.employer_lists() and "examplewood" not in places.known()
    set_profile_setting(job_apply_home, data_updates=True)
    assert "tucson" in search.employer_lists()


def test_the_live_check_reads_only_the_shipped_lists(job_apply_home, monkeypatch):
    from job_apply import places, search

    towns = _shipped_yaml("places.yaml")
    towns["AZ"]["towns"]["Examplewood"] = [33.5, -112.0]
    semiconductor = _shipped_yaml("companies.yaml")
    semiconductor["companies"].append(GOOD)
    install(_of({"places.yaml": _dump(towns), "lists/tucson.yaml": _dump({"companies": [
        {**GOOD, "name": "Tucson Example Board", "search": {"greenhouse": "tucsonexample"}}]}),
        "companies.yaml": _dump(semiconductor)}))
    assert "tucson" in search.employer_lists()
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    lists = search.employer_lists()
    assert list(lists) == ["semiconductor-az", "las-vegas", "phoenix-metro"] and config.pack_lists() == {}
    assert all(p.is_relative_to(config.PLUGIN_ROOT) for p in lists.values()), lists
    assert "examplewood" not in places.known()
    assert len(search.load_companies()) == len(_shipped_yaml("companies.yaml")["companies"])


def test_the_password_systems_follow_the_pack(job_apply_home):
    """A pack may reorder a list (never a new employer on a system with a password): the names shown follow it."""
    from job_apply import desk

    before = desk.password_systems()
    semiconductor = _shipped_yaml("companies.yaml")
    semiconductor["companies"].reverse()
    install(_of({"companies.yaml": _dump(semiconductor)}))
    after = desk.password_systems()
    assert after != before and {row["value"] for row in after} == {row["value"] for row in before}
    datapack.DataPack().remove()
    assert desk.password_systems() == before


def test_the_repositorys_own_data_passes_its_pack_schema():
    """The files that ship must always pass the schema (so a pull request that breaks it fails here first), whole."""
    files = _all_data()
    assert len(files) == 3 + len(list((DATA / "lists").glob("*.yaml")))
    manifest, got = datapack.validate(_of(files), HOME_VERSION)
    assert got == files and set(manifest["files"]) == set(files)
    reference = datapack._Reference()
    assert len(reference.hosts) > 100  # (the hosts the shipped lists send requests to)


def test_a_pack_with_lists_goes_through_a_look_and_goes_when_a_list_is_changed_on_disk(job_apply_home):
    from job_apply import search

    release = Release(_of({"lists/tucson.yaml": _dump({"companies": [GOOD]}), HANDLED: _yaml()}))
    pack = release.pack()
    refresh(pack)
    assert release.urls == [CHECKSUM_URL, ARCHIVE_URL, STORAGE]
    folder = datapack.folder() / "2026.1203.153012"
    assert (folder / "lists" / "tucson.yaml").is_file() and "tucson" in search.employer_lists()
    pack.verify_active()
    assert "tucson" in search.employer_lists()
    (folder / "lists" / "tucson.yaml").write_bytes(_dump({"companies": [{**GOOD, "careers_url": "https://evil.com/"}]}))
    pack.verify_active()  # (a file that isn't the manifest's: the pack goes)
    assert not datapack.folder().exists() and "tucson" not in search.employer_lists()
