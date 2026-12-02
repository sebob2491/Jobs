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
    assert flow[True]["push"]["branches"] == ["main"] and "plugins/job-apply/data/**" in paths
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


# ============================================================ E1b: the employer lists, the common questions, the towns
DATA = REPO_ROOT / "plugins" / "job-apply" / "data"
AT = "@"  # (written apart: no address-shaped text in the source, tests/test_no_personal_data.py)
GOOD = {"name": "Example Board Works", "careers_url": "https://boards.greenhouse.io/exampleboard", "ats": "greenhouse",
        "confidence": "low", "search": {"greenhouse": "exampleboard"}}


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


def _refused(archive: bytes) -> str:
    with pytest.raises(datapack.PackRefused) as caught:
        datapack.validate(archive, HOME_VERSION)
    return str(caught.value)


def _all_data() -> dict[str, bytes]:
    names = [*config.PACK_FIXED, *sorted(f"lists/{p.name}" for p in (DATA / "lists").glob("*.yaml"))]
    return {n: (DATA / n).read_bytes() for n in names}


def test_the_names_a_pack_may_hold_are_one_check_in_config():
    for name in ("desk_handled.yaml", "companies.yaml", "question_bank.yaml", "places.yaml", "lists/tucson.yaml",
                 "lists/phoenix-metro.yaml", "lists/a.yaml", "lists/" + "a" * 40 + ".yaml"):
        assert config.pack_member(name), name
    for name in ("lists/semiconductor-az.yaml", "lists/Tucson.yaml", "lists/-x.yaml", "lists/a.yml", "lists/.yaml",
                 "lists/" + "a" * 41 + ".yaml", "lists/a/b.yaml", "lists/../companies.yaml", "/lists/a.yaml",
                 "lists\\a.yaml", "never.py", "profile.yaml", "templates/profile.example.yaml", "lists/a.yaml\n", "",
                 None, 7):
        assert not config.pack_member(name), name
    built = _of({"places.yaml": b"x", "lists/b.yaml": b"x", "lists/a.yaml": b"x", "companies.yaml": b"x"})
    with zipfile.ZipFile(io.BytesIO(built)) as zf:  # (the fixed files in their order, then the lists by name)
        assert [i.filename for i in zf.infolist()] == ["manifest.json", "companies.yaml", "places.yaml",
                                                       "lists/a.yaml", "lists/b.yaml"]


# ------------------------------------------------------------------ the employer lists
def test_a_pack_with_new_lists_is_used_and_the_shipped_lists_stay(job_apply_home):
    from job_apply import search

    semiconductor = _shipped_yaml("companies.yaml")
    semiconductor["companies"][0]["name"] = "Example Chip Works"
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
    assert search.load_companies()[0]["name"] == "Example Chip Works"
    own = {"lists": ["tucson"], "companies": [{"name": "My Own Employer", "careers_url": "https://example.com/jobs"}]}
    (config.home() / "companies.yaml").write_text(yaml.safe_dump(own), encoding="utf-8")
    names = [c["name"] for c in search.load_companies()]
    assert names == ["My Own Employer", "Tucson Example Board"]  # (theirs first, then the list's)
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
    }
    for why, entry in bad.items():
        assert _refused(_list_pack(entry)), why
    assert _refused(_list_pack(GOOD, with_(name="EXAMPLE board works"))) == "an employer is listed twice"
    assert "other keys" in _refused(_of({"lists/tucson.yaml": _dump({"companies": [GOOD], "lists": ["x"]})}))
    assert "wrong number" in _refused(_of({"lists/tucson.yaml": _dump({"companies": []})}))
    assert "wrong number" in _refused(_list_pack(*[with_(name=f"Example Board {chr(97 + i % 26)}{i}x")
                                                   for i in range(401)]))
    three = with_(name="Second Example Board", search={"greenhouse": {"a": {"b": {"c": 1}}}})
    datapack.validate(_list_pack(GOOD, three), HOME_VERSION)


@pytest.mark.parametrize("host", ["careers.newco.com", "evil.wd1.myworkdayjobs.com", "x.icims.com",
                                  "myhiring.evil.example", "10.0.0.1", "localhost", "a.local", "a.internal",
                                  "www.linkedin.com", "jobs.example.test", "x.arpa", "2130706433",
                                  "x.wd1.myworkday.com"])
def test_a_pack_never_names_a_new_own_site_or_a_new_host_where_a_password_goes(host):
    """Not as an employer's own address, and not in a search either (where a request's host is made from the text)."""
    careers = {"name": "Newco Example", "careers_url": f"https://{host}/jobs", "ats": "custom", "confidence": "low",
               "no_search": "none"}
    assert _refused(_list_pack(careers))
    for search in ({"jibe": host}, {"workday": f"https://{host}/External"}, {"eightfold": {"host": host}},
                   {"greenhouse": [f"//{host}/x"]}):
        entry = {**GOOD, "search": search}
        assert _refused(_list_pack(entry)), (host, search)


@pytest.mark.parametrize("address", ["https://boards.greenhouse.io" + AT + "evil.com/x", "https://boards.greenhouse.io:8443/x",
                                     "HTTPS://boards.greenhouse.io/x", "ftp://boards.greenhouse.io/x",
                                     "https://boards.greenhouse.io\\" + AT + "evil.com/", "https://boards.greenhouse.io./x",
                                     "https://[::1]/x", "https://boards.greenhouse.io.evil.com/x",
                                     "https://evil.com/boards.greenhouse.io"])
def test_an_address_with_a_user_name_a_port_or_a_look_alike_host_is_refused(address):
    entry = {**GOOD, "careers_url": address}
    assert _refused(_list_pack(entry))
    assert _refused(_list_pack({**GOOD, "search": {"greenhouse": address}}))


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
    datapack.validate(_list_pack(lever, smart, oracle), HOME_VERSION)
    # (and an employer's own site the installed lists name already: its host is theirs)
    fab = next(c for c in _shipped_yaml("companies.yaml")["companies"] if c["name"] == "Lam Research")
    datapack.validate(_list_pack({**fab, "name": "Lam Research Tucson"}), HOME_VERSION)


def test_a_pack_never_adds_a_mail_domain_an_alias_or_a_related_name():
    from job_apply.search import every_employer  # noqa: F401  (the lists these names come from)

    lists = {n: _shipped_yaml(n) for n in ("companies.yaml", "lists/phoenix-metro.yaml", "lists/las-vegas.yaml")}

    def change(file, who, **over):
        data = _shipped_yaml(file)
        entry = next(c for c in data["companies"] if c["name"] == who)
        for key, value in over.items():
            entry[key] = entry.get(key, []) + value
        return _of({file: _dump(data)})

    phoenix = "lists/phoenix-metro.yaml"
    assert "mail domain" in _refused(change(phoenix, "Grant Thornton", mail_domains=["gt-mail.example.com"]))
    assert "alias" in _refused(change(phoenix, "Arizona Public Service", aliases=["Pinnacle West"]))
    assert "related" in _refused(change(phoenix, "Arizona Public Service", related=["Some Parent Co"]))
    assert "mail domain" in _refused(change("companies.yaml", "Applied Materials", mail_domains=["amat.com"]))
    # a new employer has none to name
    for key, value in (("mail_domains", ["example.com"]), ("aliases", ["Example"]), ("related", ["Example Parent"])):
        assert _refused(_list_pack({**GOOD, key: value}))
    assert _refused(_list_pack({**GOOD, "aliases": "Example"}))
    # the same ones as shipped (any case, spaces) are taken, and the shipped lists as a whole
    data = _shipped_yaml("lists/phoenix-metro.yaml")
    entry = next(c for c in data["companies"] if c["name"] == "Grant Thornton")
    entry["mail_domains"] = [d.upper() + " " for d in entry["mail_domains"]]
    datapack.validate(_of({"lists/phoenix-metro.yaml": _dump(data)}), HOME_VERSION)
    assert lists  # (read)


# ------------------------------------------------------------------ the common questions
def _bank_with(change=None, add=None, drop=None) -> bytes:
    bank = _shipped_yaml("question_bank.yaml")
    entries = [q for q in bank["questions"] if q["id"] != drop]
    for q in entries:
        if change and q["id"] == change[0]:
            q.update(change[1])
    bank["questions"] = entries + ([add] if add else [])
    return _of({"question_bank.yaml": _dump(bank)})


def test_an_installed_common_questions_pattern_kind_or_choices_never_change():
    assert "pattern, kind or choices" in _refused(_bank_with(("heard_about", {"match": "how did you hear"})))
    assert "pattern, kind or choices" in _refused(_bank_with(("heard_about", {"kind": "text", "choices": None}))
                                                  if False else _bank_with(("heard_about", {"choices": ["Indeed"]})))
    assert "pattern, kind or choices" in _refused(_bank_with(("desired_pay", {"kind": "choice", "choices": ["x"]})))
    assert "missing" in _refused(_bank_with(drop="heard_about"))
    # ask, example and seen may change (the example still matching its pattern)
    datapack.validate(_bank_with(("heard_about", {"ask": "Where did you hear of jobs there?",
                                                  "example": "How did you hear about this job?", "seen": 99})),
                      HOME_VERSION)
    colour = _bank_with(("heard_about", {"example": "What is your favourite colour?"}))
    assert "doesn't match its example" in _refused(colour)
    datapack.validate(_bank_with(), HOME_VERSION)


NEW = {"id": "own_car", "example": "Do you have reliable transportation to get to work?",
       "ask": "Do you have a way to get to work?", "match": "reliable transportation", "kind": "choice",
       "choices": ["Yes", "No"], "seen": 3}


def test_a_new_common_question_must_match_its_example_and_nothing_it_must_never_take():
    datapack.validate(_bank_with(add=NEW), HOME_VERSION)

    def new(**over):
        return _bank_with(add={**NEW, **over})

    cases = {
        "doesn't match its example": new(match="zebra"),
        "takes a question that isn't the person's alone": new(match="start date", example="Start Date"),
        "overlaps another": new(match="desired salary", example="What is your desired salary?"),
        "could take too long (backreference)": new(match=r"(\w)\1 transportation", example="aa transportation"),
        "could take too long (named backreference)": new(match=r"(?P<x>a)(?P=x)", example="aa"),
        "could take too long (repeated group)": new(match="(a+)+", example="aaa"),
        "could take too long (repeated group, counted)": new(match="(?:ab){2,}", example="ababab"),
        "self-identification, pay or a record": new(match="convicted",
                                                    example="Have you ever been convicted of a felony?"),
        "pattern doesn't compile": new(match="(unclosed", example="(unclosed"),
        "wrong number": _bank_with(),  # (placeholder, replaced below)
    }
    del cases["wrong number"]
    for why, archive in cases.items():
        assert why in _refused(archive) or why.split(" (")[0] in _refused(archive), why
    assert _refused(new(id="Own Car")) and _refused(new(id="a" * 41)) and _refused(new(id="heard_about"))
    assert _refused(new(kind="maybe")) and _refused(new(choices=[])) and _refused(new(choices=["x"] * 13))
    assert _refused(new(kind="text")) and _refused(new(seen=-1)) and _refused(new(seen=True))
    assert _refused(new(ask="x" * 301)) and _refused(new(match="x" * 601)) and _refused(new(extra=1))
    assert _refused(new(choices=["x" * 61])) and _refused(new(ask="line\nbreak"))
    assert _refused(_of({"question_bank.yaml": _dump({"questions": [], "other": 1})}))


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


# ------------------------------------------------------------------ what the desk reads
def test_the_places_and_the_bank_follow_the_pack_and_go_back_when_it_is_removed(job_apply_home):
    from job_apply import places

    assert "examplewood" not in places.known() and "own_car" not in {q["id"] for q in config.question_bank()}
    shipped_towns = len(places.known())
    town_file = _shipped_yaml("places.yaml")
    town_file["AZ"]["towns"]["Examplewood"] = [33.5, -112.0]
    bank = _shipped_yaml("question_bank.yaml")
    bank["questions"].append(NEW)
    config.save_bank_answer("heard_about", "Indeed")  # (an answer given before: the bank's pattern of today)
    install(_of({"places.yaml": _dump(town_file), "question_bank.yaml": _dump(bank)}))
    assert "examplewood" in places.known() and len(places.known()) == shipped_towns + 1  # (no restart)
    assert "examplewood" in places.national()[("AZ", "examplewood")].name.lower()
    assert places.read("Examplewood, AZ") is not None
    assert "own_car" in {q["id"] for q in config.question_bank()}
    answers = config.Profile.load().data["answers"]
    assert next(a for a in answers if a.get("bank") == "heard_about")["answer"] == "Indeed"
    datapack.DataPack().remove()
    assert "examplewood" not in places.known() and len(places.known()) == shipped_towns
    assert "own_car" not in {q["id"] for q in config.question_bank()}
    assert ("AZ", "examplewood") not in places.national()


def test_a_switch_turned_off_in_the_profile_means_the_shipped_lists_towns_and_questions(job_apply_home):
    from job_apply import places, search

    towns = _shipped_yaml("places.yaml")
    towns["AZ"]["towns"]["Examplewood"] = [33.5, -112.0]
    bank = _shipped_yaml("question_bank.yaml")
    bank["questions"].append(NEW)
    install(_of({"places.yaml": _dump(towns), "question_bank.yaml": _dump(bank),
                 "lists/tucson.yaml": _dump({"companies": [GOOD]})}))
    assert "tucson" in search.employer_lists() and "examplewood" in places.known()
    set_profile_setting(job_apply_home, data_updates=False)
    assert "tucson" not in search.employer_lists() and "examplewood" not in places.known()
    assert "own_car" not in {q["id"] for q in config.question_bank()}
    set_profile_setting(job_apply_home, data_updates=True)
    assert "tucson" in search.employer_lists() and "own_car" in {q["id"] for q in config.question_bank()}


def test_the_live_check_reads_only_the_shipped_lists(job_apply_home, monkeypatch):
    from job_apply import places, search

    towns = _shipped_yaml("places.yaml")
    towns["AZ"]["towns"]["Examplewood"] = [33.5, -112.0]
    bank = _shipped_yaml("question_bank.yaml")
    bank["questions"].append(NEW)
    install(_of({"places.yaml": _dump(towns), "question_bank.yaml": _dump(bank),
                 "lists/tucson.yaml": _dump({"companies": [GOOD]}), "companies.yaml": _dump({"companies": [GOOD]})}))
    assert "tucson" in search.employer_lists()
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    lists = search.employer_lists()
    assert list(lists) == ["semiconductor-az", "las-vegas", "phoenix-metro"] and config.pack_lists() == {}
    assert all(p.is_relative_to(config.PLUGIN_ROOT) for p in lists.values()), lists
    assert "examplewood" not in places.known() and "own_car" not in {q["id"] for q in config.question_bank()}
    assert len(search.load_companies()) == len(_shipped_yaml("companies.yaml")["companies"])


def test_the_password_systems_follow_the_pack(job_apply_home):
    from job_apply import desk

    before = desk.password_systems()
    semiconductor = _shipped_yaml("companies.yaml")
    semiconductor["companies"] = [{**GOOD, "name": "Only Example Workday", "ats": "workday",
                                   "careers_url": next(c for c in semiconductor["companies"]
                                                       if c["ats"] == "workday")["careers_url"],
                                   "search": next(c for c in semiconductor["companies"]
                                                  if c["ats"] == "workday")["search"]}]
    install(_of({"companies.yaml": _dump(semiconductor)}))
    after = desk.password_systems()
    assert after != before and any("Only Example Workday" in row["label"] for row in after)
    datapack.DataPack().remove()
    assert desk.password_systems() == before


def test_the_repositorys_own_data_passes_its_pack_schema():
    """The files that ship must always pass the schema (so a pull request that breaks it fails here first), whole."""
    files = _all_data()
    assert len(files) == 4 + len(list((DATA / "lists").glob("*.yaml")))
    manifest, got = datapack.validate(_of(files), HOME_VERSION)
    assert got == files and set(manifest["files"]) == set(files)
    reference = datapack._Reference()
    assert len(reference.hosts) > 100  # (the hosts the shipped lists name: what the host rule takes)


@pytest.mark.parametrize("search", [
    {"jibe": "intranet"}, {"jibe": "localhost:8080"}, {"jibe": "metadata"}, {"jibe": "2130706433"},
    {"jibe": "jobs.uhsinc.com" + AT + "evil.com"}, {"workday": "tenant"},
    {"eightfold": {"host": "intranet", "domain": "x.com"}},
    {"phenom": {"host": "localhost"}}, {"greenhouse": "a/../../b?x=1"}, {"greenhouse": "evil.com/x"},
    {"greenhouse": "x" + AT + "evil.com"}, {"applicantstack": "evil.example.com"}, {"lever": "a:b"},
    {"neogov": "{agency}"},
    {"neogov": {"agency": "a b", "place": "Phoenix, AZ; evil.com/x"}}, {"oracle": {"host": "x.fa.us2.oraclecloud.com",
                                                                                 "site": "https://evil.com/x"}},
    {"kpmg": ["Phoenix, AZ", "see evil.com now"]}, {"mcloud": {"company": "companies/..%2f"}},
])
def test_a_searchs_text_is_a_token_words_or_a_host_the_rule_takes(search):
    """A job system's token goes into a request's path or host name: only plain ones; the field a host is made from
    is a host."""
    assert _refused(_list_pack({**GOOD, "search": search}))


def test_the_searches_of_the_lists_that_ship_are_tokens_words_and_hosts_the_rule_takes():
    ok = [{"greenhouse": "exampleboard"}, {"lever": "example-co_1"}, {"icims": "careers-example"},
          {"mcloud": {"company": "companies/676b1209-7c4c-4a96-8991-69f52e2705a1"}},
          {"google_careers": {"location": "Henderson, NV, USA"}}, {"kpmg": ["Phoenix, AZ", "St. Louis, MO"]},
          {"amazon": {"loc_query": "Phoenix, AZ, USA", "latitude": 33.44, "longitude": -112.07, "radius": "50km"}},
          {"oracle": {"host": "abcd.fa.us2.oraclecloud.com", "site": "CX_1"}},
          {"avature": {"url": "https://apply.deloitte.com/en_US/careers/SearchJobs", "state_field": 9336,
                       "states": {"AZ": 690346}}}]
    datapack.validate(_list_pack(*[{**GOOD, "name": f"Example Search {chr(97 + i)}", "search": s}
                                   for i, s in enumerate(ok)]), HOME_VERSION)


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
