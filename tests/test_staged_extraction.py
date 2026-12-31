"""Tests for two-phase staged extraction: stage every member, then swap all in."""

import os
import stat
import sys
import time
import zipfile

import pytest

from redfetch import download, utils


def test_is_safe_path_allows_children_and_blocks_traversal(tmp_path):
    assert utils.is_safe_path(str(tmp_path), str(tmp_path / "sub" / "file.lua")) is True
    assert utils.is_safe_path(str(tmp_path), str(tmp_path)) is True
    assert utils.is_safe_path(str(tmp_path), str(tmp_path / ".." / "evil.lua")) is False


@pytest.mark.skipif(sys.platform != "win32", reason="drive semantics")
def test_is_safe_path_cross_drive_is_false_not_an_error():
    # commonpath raised ValueError for paths on different drives; must just be False.
    assert utils.is_safe_path("C:\\base", "D:\\evil.dll") is False


def _make_stale(path):
    """Backdate a sidecar past the sweep's age threshold so it reads as prior-run debris."""
    old = time.time() - download._STALE_DEBRIS_AGE - 60
    os.utime(path, (old, old))


def _open_zip(tmp_path, files):
    zpath = tmp_path / "res.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return zipfile.ZipFile(zpath)


def test_extracts_and_swaps_all_members(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    with _open_zip(tmp_path, {"a.txt": b"new-a", "sub/b.txt": b"new-b"}) as zf:
        download.extract_with_structure(zf, str(dest), [])

    assert (dest / "a.txt").read_bytes() == b"new-a"
    assert (dest / "sub" / "b.txt").read_bytes() == b"new-b"
    assert not list(dest.rglob("*.rfnew"))


def test_stage_failure_aborts_before_any_swap(tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "a.txt").write_bytes(b"old-a")
    (dest / "b.txt").write_bytes(b"old-b")

    real_copy = download.shutil.copyfileobj
    calls = {"n": 0}

    def flaky_copy(src, dst, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real_copy(src, dst, *a, **k)

    monkeypatch.setattr(download.shutil, "copyfileobj", flaky_copy)
    with _open_zip(tmp_path, {"a.txt": b"new-a", "b.txt": b"new-b"}) as zf:
        with pytest.raises(OSError):
            download.extract_with_structure(zf, str(dest), [])

    # Nothing swapped and no staged temps left: the install is never half-updated.
    assert (dest / "a.txt").read_bytes() == b"old-a"
    assert (dest / "b.txt").read_bytes() == b"old-b"
    assert not list(dest.rglob("*.rfnew"))


def test_swap_failure_still_applies_remaining_files(tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "a.txt").write_bytes(b"old-a")
    (dest / "b.txt").write_bytes(b"old-b")

    real_swap = download._swap_into_place

    def flaky_swap(tmp, target):
        if target.endswith("a.txt"):
            raise PermissionError("held open")
        return real_swap(tmp, target)

    monkeypatch.setattr(download, "_swap_into_place", flaky_swap)
    with _open_zip(tmp_path, {"a.txt": b"new-a", "b.txt": b"new-b"}) as zf:
        with pytest.raises(OSError):
            download.extract_with_structure(zf, str(dest), [])

    assert (dest / "a.txt").read_bytes() == b"old-a"  # held-open file keeps old bytes
    assert (dest / "b.txt").read_bytes() == b"new-b"  # everything swappable still applied


def test_skip_if_identical_leaves_file_untouched(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    target = dest / "a.txt"
    target.write_bytes(b"same")
    before = target.stat().st_mtime_ns

    with _open_zip(tmp_path, {"a.txt": b"same"}) as zf:
        download.extract_with_structure(zf, str(dest), [])

    assert target.stat().st_mtime_ns == before
    assert not list(dest.rglob("*.rfnew"))


def test_duplicate_flatten_targets_last_member_wins(tmp_path):
    # both members map to one target; pre-dedupe this crashed the second swap
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "config.lua").write_bytes(b"old")

    with _open_zip(tmp_path, {"x/config.lua": b"111", "y/config.lua": b"222"}) as zf:
        download.extract_flattened(zf, str(dest), [])

    assert (dest / "config.lua").read_bytes() == b"222"
    assert not list(dest.rglob("*.rfnew"))


@pytest.mark.skipif(sys.platform != "win32", reason="case-insensitive filesystem")
def test_case_colliding_members_dedupe_to_one_swap(tmp_path):
    # distinct zip entries, same NTFS file: dedupe must be case-insensitive
    dest = tmp_path / "dest"
    dest.mkdir()
    with _open_zip(tmp_path, {"Same.txt": b"111", "same.txt": b"222"}) as zf:
        download.extract_with_structure(zf, str(dest), [])

    files = list(dest.iterdir())
    assert len(files) == 1
    assert files[0].read_bytes() == b"222"


def test_nonpermission_swap_failure_isolated(tmp_path, monkeypatch):
    # AV-quarantine class: a vanished .rfnew must not abort the remaining swaps
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "a.txt").write_bytes(b"old-a")
    (dest / "b.txt").write_bytes(b"old-b")

    real_swap = download._swap_into_place

    def flaky_swap(tmp, target):
        if target.endswith("a.txt"):
            raise FileNotFoundError("rfnew vanished")
        return real_swap(tmp, target)

    monkeypatch.setattr(download, "_swap_into_place", flaky_swap)
    with _open_zip(tmp_path, {"a.txt": b"new-a", "b.txt": b"new-b"}) as zf:
        with pytest.raises(OSError):
            download.extract_with_structure(zf, str(dest), [])

    assert (dest / "a.txt").read_bytes() == b"old-a"
    assert (dest / "b.txt").read_bytes() == b"new-b"
    assert not list(dest.rglob("*.rfnew"))


def test_readonly_target_updated_in_place(tmp_path, monkeypatch):
    # CD-era installs: read-only maps must update without displacement debris.
    # simulate Windows semantics (replace onto RO dst fails) so posix CI pins this too
    dest = tmp_path / "dest"
    dest.mkdir()
    target = dest / "map.txt"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)

    real_replace = os.replace

    def readonly_replace(src, dst):
        if os.path.exists(dst) and not os.access(dst, os.W_OK):
            raise PermissionError("read-only destination")
        return real_replace(src, dst)

    monkeypatch.setattr(download.os, "replace", readonly_replace)
    with _open_zip(tmp_path, {"map.txt": b"new"}) as zf:
        download.extract_with_structure(zf, str(dest), [])

    assert target.read_bytes() == b"new"
    assert not list(dest.rglob("*.rfold*"))


async def test_readonly_target_single_file_download(tmp_path, monkeypatch):
    # non-zip downloads must share the staged-swap read-only handling
    # simulate Windows semantics (replace onto RO dst fails) so posix CI pins this too
    target = tmp_path / "zones.navmesh"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)

    real_replace = os.replace

    def readonly_replace(src, dst):
        if os.path.exists(dst) and not os.access(dst, os.W_OK):
            raise PermissionError("read-only destination")
        return real_replace(src, dst)

    monkeypatch.setattr(download.os, "replace", readonly_replace)

    async def fake_stream(resp, file_path, hasher):
        tmp = file_path + ".dl"
        with open(tmp, "wb") as f:
            f.write(b"new")
        return tmp

    monkeypatch.setattr(download, "_stream_to_tempfile", fake_stream)

    class FakeResp:
        headers = {}

        def raise_for_status(self):
            pass

    class FakeStream:
        async def __aenter__(self):
            return FakeResp()

        async def __aexit__(self, *exc):
            return False

    class FakeClient:
        def stream(self, *args, **kwargs):
            return FakeStream()

    ok = await download.download_file_async(FakeClient(), "http://x", str(target))

    assert ok is True
    assert target.read_bytes() == b"new"
    assert not list(tmp_path.rglob("*.rfold*"))


def test_remove_if_exists_clears_readonly(tmp_path, monkeypatch):
    # displaced .rfold files keep the read-only bit; sweep must still delete them.
    # simulate Windows semantics (unlink of RO file fails) so posix CI pins this too
    debris = tmp_path / "old.dll.rfold"
    debris.write_bytes(b"x")
    os.chmod(debris, stat.S_IREAD)

    real_remove = os.remove

    def readonly_remove(path):
        if not os.access(path, os.W_OK):
            raise PermissionError("read-only file")
        real_remove(path)

    monkeypatch.setattr(download.os, "remove", readonly_remove)
    download._remove_if_exists(str(debris))

    assert not debris.exists()


def test_directory_shadowing_a_file_member_fails_loudly(tmp_path):
    # never silently displace a directory (and the user files inside) to .rfold
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "data").mkdir()
    (dest / "data" / "keep.txt").write_bytes(b"user file")

    with _open_zip(tmp_path, {"data": b"now a file"}) as zf:
        with pytest.raises(OSError):
            download.extract_with_structure(zf, str(dest), [])

    assert (dest / "data" / "keep.txt").read_bytes() == b"user file"
    assert not list(dest.rglob("*.rfold*"))
    assert not list(dest.rglob("*.rfnew"))


def test_displaced_rfold_survives_same_run_sweep(tmp_path, monkeypatch):
    # rename keeps the old file's mtime: without a fresh stamp, a concurrent
    # extraction's sweep would eat the .rfold before a rollback could use it
    target = tmp_path / "MQ2Foo.dll"
    target.write_bytes(b"old")
    _make_stale(target)
    tmp = tmp_path / "MQ2Foo.dll.rfnew"
    tmp.write_bytes(b"new")

    real_replace = os.replace
    state = {"raised": False}

    def fake_replace(src, dst):
        if not state["raised"] and os.fspath(src) == str(tmp):
            state["raised"] = True
            raise PermissionError("mapped image")
        return real_replace(src, dst)

    monkeypatch.setattr(download.os, "replace", fake_replace)

    assert download._swap_into_place(str(tmp), str(target)) is True
    download.sweep_stale_swap_files(str(tmp_path))

    assert (tmp_path / "MQ2Foo.dll.rfold").read_bytes() == b"old"


def test_locked_swap_falls_back_to_numbered_rfold(tmp_path, monkeypatch):
    # multibox: the canonical .rfold is still a mapped image from a prior update
    target = tmp_path / "MQ2Foo.dll"
    target.write_bytes(b"gen2")
    stale = tmp_path / "MQ2Foo.dll.rfold"
    stale.write_bytes(b"gen1")
    tmp = tmp_path / "MQ2Foo.dll.rfnew"
    tmp.write_bytes(b"gen3")

    real_replace = os.replace
    state = {"fastpath_raised": False}

    def fake_replace(src, dst):
        if not state["fastpath_raised"] and os.fspath(src) == str(tmp) and os.fspath(dst) == str(target):
            state["fastpath_raised"] = True
            raise PermissionError("target is a mapped image")
        return real_replace(src, dst)

    monkeypatch.setattr(download.os, "replace", fake_replace)
    monkeypatch.setattr(download, "_remove_if_exists", lambda path: None)  # sidecars "locked"

    assert download._swap_into_place(str(tmp), str(target)) is True
    assert target.read_bytes() == b"gen3"
    assert stale.read_bytes() == b"gen1"  # the mapped prior generation was left alone
    assert (tmp_path / "MQ2Foo.dll.rfold1").read_bytes() == b"gen2"


def test_failed_final_swap_rolls_back_displaced_target(tmp_path, monkeypatch):
    # AV holds the .rfnew: the displaced original must come back, never a missing target
    target = tmp_path / "MQ2Foo.dll"
    target.write_bytes(b"old")
    tmp = tmp_path / "MQ2Foo.dll.rfnew"
    tmp.write_bytes(b"new")

    real_replace = os.replace

    def fake_replace(src, dst):
        if os.fspath(src) == str(tmp) and os.fspath(dst) == str(target):
            raise PermissionError("rfnew held by scanner")
        return real_replace(src, dst)

    monkeypatch.setattr(download.os, "replace", fake_replace)

    with pytest.raises(PermissionError):
        download._swap_into_place(str(tmp), str(target))

    assert target.read_bytes() == b"old"
    assert not (tmp_path / "MQ2Foo.dll.rfold").exists()
    assert not tmp.exists()


def test_sweep_recurses_and_removes_sidecars(tmp_path):
    (tmp_path / "plugins").mkdir()
    keep = tmp_path / "keep.dll"
    keep.write_bytes(b"x")
    for stale in (tmp_path / "old.dll.rfold", tmp_path / "gen1.dll.rfold1", tmp_path / "plugins" / "new.dll.rfnew"):
        stale.write_bytes(b"x")
        _make_stale(stale)

    download.sweep_stale_swap_files(str(tmp_path))

    assert keep.exists()
    assert not (tmp_path / "old.dll.rfold").exists()
    assert not (tmp_path / "gen1.dll.rfold1").exists()
    assert not (tmp_path / "plugins" / "new.dll.rfnew").exists()


def test_sweep_spares_fresh_sidecars(tmp_path):
    # A fresh .rfnew is another concurrent extraction's in-flight staging, not debris.
    fresh = tmp_path / "a.lua.rfnew"
    fresh.write_bytes(b"x")

    download.sweep_stale_swap_files(str(tmp_path))

    assert fresh.exists()


def test_startup_debris_sweep_covers_install_dirs(tmp_path, monkeypatch):
    vvmq = tmp_path / "vvmq"
    vvmq.mkdir()
    debris = vvmq / "MacroQuest.exe.rfold"
    debris.write_bytes(b"x")
    _make_stale(debris)
    monkeypatch.setattr(utils, "get_vvmq_path", lambda: str(vvmq))
    monkeypatch.setattr(utils, "get_myseq_path", lambda: None)
    # A missing/unconfigured dir must not break the sweep of the others.
    monkeypatch.setattr(utils, "get_current_download_folder", lambda: str(tmp_path / "missing"))

    download.sweep_stale_update_debris()

    assert not debris.exists()


#
# UI zips
#

UI, LUA = "uifiles", "lua"
STOCK = {"EQUI.xml": b"stock"}


@pytest.mark.parametrize(
    "name, expected",
    [
        ("cannon/EQUI.xml", (UI, "cannon/EQUI.xml")),
        ("cannon/", (UI, "cannon")),
        ("./cannon/sub/a.tga", (UI, "cannon/sub/a.tga")),
        ("MacroQuest/Lua/x/init.lua", (LUA, "x/init.lua")),
        ("README.txt", None),
        ("default/EQUI.xml", None),
        ("Default/EQUI.xml", None),
        ("x/../default/EQUI.xml", None),
        ("../uifiles/README.txt", None),
        ("/default/EQUI.xml", None),
        ("macroquest/", None),
        ("macroquest/lua", None),
        ("macroquest/lua/../config/x.ini", None),
    ],
)
def test_ui_route(name, expected):
    assert download._ui_route(name, UI, LUA) == expected


@pytest.fixture
def uifiles(tmp_path):
    default = tmp_path / "eq" / "uifiles" / "default"
    default.mkdir(parents=True)
    (default / "EQUI.xml").write_bytes(b"stock")
    return default.parent


def _extract_ui(uifiles, files, protected=()):
    with _open_zip(uifiles.parent, files) as zf:
        download.extract_with_structure(zf, str(uifiles), list(protected), str(uifiles.parent / "lua"))


def _default(uifiles):
    return {p.name: p.read_bytes() for p in (uifiles / "default").iterdir()}


async def test_ui_download_splits_skin_and_script(uifiles, monkeypatch, capsys):
    # resource 3386's target zip, through all three download functions
    files = {
        "Freq_di28889/EQUI.xml": b"skin",
        "macroquest/": b"",
        "macroquest/lua/": b"",
        "macroquest/lua/noobs_layout/init.lua": b"script",
        "macroquest/MQ2TargetInfo.ini": b"settings",
    }

    async def fake_download(client, url, file_path, md5):
        _open_zip(uifiles, files).close()  # leaves uifiles/res.zip
        return True

    monkeypatch.setattr(download, "download_file_async", fake_download)
    eq = uifiles.parent

    assert await download.download_install_target_async(
        client=None,
        resource_id="3386",
        download_url="http://x",
        filename="res.zip",
        file_hash=None,
        folder_path=str(uifiles),
        protected_files=[],
        ui_lua_path=str(eq / "lua"),
    )

    assert sorted(p.name for p in uifiles.iterdir()) == ["Freq_di28889", "default"]
    assert (uifiles / "Freq_di28889" / "EQUI.xml").read_bytes() == b"skin"
    assert (eq / "lua" / "noobs_layout" / "init.lua").read_bytes() == b"script"
    assert not list(eq.rglob("*.ini"))
    assert "Skipped macroquest (1 file)" in capsys.readouterr().out


def test_ui_zip_skips_default_and_loose_files(uifiles, capsys):
    _extract_ui(
        uifiles,
        {
            "default/": b"",
            "default/EQUI.xml": b"broken",
            "default/sub/a.tga": b"broken",
            "../uifiles/default/EQUI.xml": b"broken",
            "README.txt": b"readme",
            "LICENSE": b"license",
            "cannon/EQUI.xml": b"cannon",
        },
    )

    assert _default(uifiles) == STOCK
    assert sorted(p.name for p in uifiles.iterdir()) == ["cannon", "default"]
    out = capsys.readouterr().out
    assert "Skipped default (2 files)" in out  # the folder entry isn't counted
    assert "Skipped loose files (2 files)" in out


@pytest.mark.skipif(sys.platform != "win32", reason="names Windows opens as default")
def test_ui_zip_cannot_reach_default_by_another_name(uifiles):
    names = ["default./EQUI.xml", "default::$INDEX_ALLOCATION/EQUI.xml", "Default./new.xml::$DATA"]
    _extract_ui(uifiles, dict.fromkeys(names, b"broken"))

    assert _default(uifiles) == STOCK


def test_ui_zip_cannot_reach_default_through_a_link(uifiles):
    (uifiles / "cannon").mkdir()
    for link in (uifiles / "linked", uifiles / "cannon" / "nested"):
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(uifiles / "default"), str(link))  # needs no privilege, unlike a symlink
        else:
            link.symlink_to(uifiles / "default")

    _extract_ui(uifiles, {"linked/EQUI.xml": b"broken", "cannon/nested/new.xml": b"broken"})

    assert _default(uifiles) == STOCK


def test_ui_zip_keeps_protected_file(uifiles):
    mine = uifiles / "cannon" / "EQUI_Animations.xml"
    mine.parent.mkdir()
    mine.write_bytes(b"mine")

    _extract_ui(uifiles, {"cannon/EQUI_Animations.xml": b"theirs", "cannon/EQUI.xml": b"new"}, ["equi_animations.xml"])

    assert mine.read_bytes() == b"mine"
    assert (uifiles / "cannon" / "EQUI.xml").read_bytes() == b"new"


def test_plain_zip_keeps_default_and_loose_files(tmp_path, capsys):
    dest = tmp_path / "dest"
    dest.mkdir()
    with _open_zip(tmp_path, {"default/a.txt": b"a", "macroquest/b.txt": b"b", "README.txt": b"c"}) as zf:
        download.extract_with_structure(zf, str(dest), [])

    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*.txt")) == [
        "README.txt",
        "default/a.txt",
        "macroquest/b.txt",
    ]
    assert "Skipped" not in capsys.readouterr().out
