"""List updates between versions (datapack.py, design E1a): the data pack of `desk_handled.yaml` fetched from the
repository's own `data-pack` Release. Every fetch goes through a fake Release (httpx.MockTransport): no test reaches the
network. Made-up employers only: the repo is public."""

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

HOME_VERSION = "0.4.19"  # (the installed version in these tests: datapack.MIN_PLUGIN's)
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
        json.dumps({"repository": "https://github.com/someone/Else.git", "version": "0.4.19"}), encoding="utf-8")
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
    lambda m: m.update(sha="b" * 39), lambda m: m.update(plugin="v0.4.19"), lambda m: m.update(min_plugin=""),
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
    needs = _built(min_plugin="0.4.20")
    older = _built(plugin="0.4.18")
    for archive in (needs, older):
        with pytest.raises(datapack.PackRefused):
            datapack.validate(archive, HOME_VERSION)
        refresh(Release(archive).pack())
        assert config.data_file(HANDLED) == shipped()
    datapack.validate(_built(plugin="0.4.20", min_plugin="0.4.19"), HOME_VERSION)  # (later than this version: fine)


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


@pytest.mark.parametrize("failure", ["offline", "500", "not a zip", "validate raises", "too slow"])
def test_any_failure_says_nothing_and_changes_nothing(failure, monkeypatch, caplog):
    first = Release(_pack(names=("Example Fab",), day="2026-12-01"))
    pack = first.pack()
    refresh(pack)
    before = (pack.state(), config.handled_employers(), json.loads((datapack.folder() / "current.json").read_text()))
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
    after = (pack.state(), config.handled_employers(), json.loads((datapack.folder() / "current.json").read_text()))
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
    assert config.data_file("question_bank.yaml") == config.PLUGIN_ROOT / "data" / "question_bank.yaml"
    assert config.data_file("../profile.yaml") == config.PLUGIN_ROOT / "data" / "../profile.yaml"


@pytest.mark.parametrize("damage", ["current names a version that isn't one", "no manifest", "file missing",
                                    "pack for an older version", "pack needing a newer one", "current isn't json"])
def test_a_pack_that_cant_be_read_back_is_not_used(damage):
    install(_pack())
    version = json.loads((datapack.folder() / "current.json").read_text(encoding="utf-8"))["version"]
    base = datapack.folder() / version
    if damage.startswith("current names"):
        (datapack.folder() / "current.json").write_text(json.dumps({"version": "../x"}), encoding="utf-8")
    elif damage == "no manifest":
        (base / datapack.MANIFEST).unlink()
    elif damage == "file missing":
        (base / HANDLED).unlink()
    elif damage == "pack for an older version":
        manifest = json.loads((base / datapack.MANIFEST).read_text(encoding="utf-8"))
        manifest["plugin"] = "0.4.18"
        (base / datapack.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    elif damage == "pack needing a newer one":
        manifest = json.loads((base / datapack.MANIFEST).read_text(encoding="utf-8"))
        manifest["min_plugin"] = "0.4.20"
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
    version = json.loads((datapack.folder() / "current.json").read_text(encoding="utf-8"))["version"]
    (datapack.folder() / version / HANDLED).write_bytes(_yaml(("Tampered Fab",)))
    pack.verify_active()
    assert not datapack.folder().exists() and config.data_file(HANDLED) == shipped()
    install(archive)
    shutil.rmtree(datapack.folder() / version / HANDLED, ignore_errors=True)
    (datapack.folder() / version / HANDLED).unlink()
    pack.verify_active()  # (a file gone)
    assert not datapack.folder().exists()
    install(archive)
    monkeypatch.setattr(config, "plugin_version", lambda: "0.4.20")  # (the person updated the plugin since)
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
    assert datapack.pack_bytes(files, sha="c" * 40, time=_epoch("2025-12-03"), plugin="0.4.19") == datapack.pack_bytes(
        files, sha="c" * 40, time=_epoch("2025-12-03"), plugin="0.4.19")
    built = datapack.pack_bytes(files, sha="c" * 40, time=_epoch("2025-12-03"), plugin="0.4.19")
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
    assert datapack.FILES == config.PACK_FILES == ("desk_handled.yaml",) and datapack.FOLDER == config.PACK_FOLDER
    assert datapack.FORMAT == 1 and re.fullmatch(r"\d+\.\d+\.\d+", datapack.MIN_PLUGIN)


def test_the_workflow_builds_read_only_and_publishes_in_a_job_that_runs_no_repository_code():
    text = (REPO_ROOT / ".github" / "workflows" / "data-pack.yml").read_text(encoding="utf-8")
    flow = yaml.safe_load(text)
    uses = re.findall(r"uses:\s*(\S+)", text)
    assert uses and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in uses), uses
    assert len(re.findall(r"--latest=false", text)) == 2  # (on create and on edit)
    assert 'case "$latest" in' in text and "releases/latest" in text
    paths = flow[True]["push"]["paths"]  # ("on" reads as True)
    assert flow[True]["push"]["branches"] == ["main"] and "plugins/job-apply/data/desk_handled.yaml" in paths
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
