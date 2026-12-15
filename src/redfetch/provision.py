"""Provision a server's EverQuest folder from a clean RoF2 copy (zip, iso or folder)."""
# standard
import asyncio
import os
import shutil
import tempfile
import time
import zipfile
import zlib
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path, PureWindowsPath
from zipfile import BadZipFile, ZipFile

# third-party
import pycdlib
from rich.filesize import decimal
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_fixed

# local
from redfetch import config
from redfetch import detecteq
from redfetch import download
from redfetch import laa
from redfetch import patcher
from redfetch import servers
from redfetch import utils


TEMP_PREFIX = ".redfetch-provision-"  # a later run sweeps up leftovers with this prefix

_COPY_CHUNK = 1024 * 1024
_TICK_SECONDS = 0.1  # report progress at most this often, not on every 1 MB chunk

# Free space that must remain after the copy.
FREE_SPACE_CUSHION = 1024 ** 3

# One clean source serves every emu server, so it's saved under EMU, not per server.
SOURCE_ENV = "EMU"
SOURCE_KEY = "CLEAN_SOURCE"

NO_SOURCE_MESSAGE = (
    "Your clean archive of the EverQuest RoF2 client, such as a zip, iso, "
    "DVD or folder, is required for this feature."
)

# Shown to the user before they start.
STEPS_NOTE = (
    "Copies the source files into the new folder, downloads the server's "
    "patcher into it (if specified), then sets eqgame.exe to use 4GB of memory."
)

# Reported once the folder has landed, so callers know cancelling is no longer possible.
FINISHING_LABEL = "Finishing setup"

_DAMAGED_ISO = "{name} is damaged: it's shorter than it says it is."

# What this Python's zipfile can decompress
_ZIP_METHODS = frozenset(
    getattr(zipfile, name)
    for name in ("ZIP_STORED", "ZIP_DEFLATED", "ZIP_BZIP2", "ZIP_LZMA", "ZIP_ZSTANDARD")
    if hasattr(zipfile, name)
)

# fraction is None while a step can't be measured.
ProgressCallback = Callable[[str, float | None], None]


class ProvisionError(Exception):
    """A failure whose message is written for the user."""


class ProvisionCancelled(ProvisionError):
    """The user backed out. A notice, not an error."""


class SourceKind(Enum):
    ZIP = auto()
    ISO = auto()
    TREE = auto()


SOURCE_ARCHIVES = {".zip": SourceKind.ZIP, ".iso": SourceKind.ISO}


@dataclass(frozen=True, slots=True)
class SourcePlan:
    """What a scan of the source found, and what copying it would cost."""
    kind: SourceKind
    root: PureWindowsPath | Path  # the folder holding eqgame.exe: inside the zip or on disk
    total_bytes: int
    file_count: int


@dataclass(frozen=True, slots=True)
class ProvisionResult:
    """Where the new folder landed, and anything the user should know about it."""
    destination: Path
    notices: tuple[str, ...] = ()


#
# the clean source setting
#

def clean_source() -> str:
    """The remembered clean RoF2 source, or ''."""
    return str(config.settings.from_env(SOURCE_ENV).get(SOURCE_KEY) or "")


def set_clean_source(path: str | None) -> None:
    """Save the clean source, refusing one redfetch can't read or a folder a server is using."""
    value = str(path or "").strip()
    if value:
        value = os.path.abspath(value)  # redfetch may run from another folder next time
        check_source(value)
    config.update_setting([SOURCE_KEY], value or None, env=SOURCE_ENV)


def clean_source_conflicts(path: str) -> list[str]:
    """Describe each server folder that overlaps path, like "the EverQuest folder for Lazarus"."""
    conflicts = []
    for env in config.MULTI_SERVER_ENVS:
        if utils.paths_overlap(path, config.settings.from_env(env).get("EQPATH")):
            conflicts.append(f"the EverQuest folder in use on {config.ENVS[env]}")
        for slug, entry in servers.list_servers(env).items():
            if utils.paths_overlap(path, entry.get("eqpath")):
                conflicts.append(f"the EverQuest folder for {entry.get('label') or slug}")
        if utils.paths_overlap(path, servers.generic_eqpath(env)):
            conflicts.append(f"the EverQuest folder for {config.BARE_SERVER_LABEL}")
    return conflicts


#
# reading the source
#

def check_source(path: str) -> SourceKind:
    """Classify the source, refusing a folder that overlaps a server's EverQuest folder."""
    kind = classify_source(path)
    if kind is SourceKind.TREE:  # playing patches the folder's files, not an archive kept in it
        conflicts = clean_source_conflicts(path)
        if conflicts:
            raise ProvisionError(
                f"That folder is {conflicts[0]}, so it isn't a clean copy. Playing on "
                "a server patches its folder. Point redfetch at your untouched RoF2 copy."
            )
    return kind


def classify_source(path: str) -> SourceKind:
    """Tell whether the source is a folder, a .zip or an .iso, going by its extension."""
    if not path:
        raise ProvisionError(NO_SOURCE_MESSAGE)
    if os.path.isdir(path):
        return SourceKind.TREE
    if not os.path.exists(path):
        raise ProvisionError(f"Your clean RoF2 copy wasn't found: {path}")
    suffix = os.path.splitext(path)[1].lower()
    if suffix in SOURCE_ARCHIVES:
        return SOURCE_ARCHIVES[suffix]
    raise ProvisionError(
        f"redfetch can't read {os.path.basename(path)} as a clean RoF2 copy: "
        "it takes a .zip, an .iso, or a folder."
    )


def _member_path(name: str) -> PureWindowsPath:
    """Read a zip or disc path as a Windows path, so "/RoF2\\EQGAME.EXE" and "RoF2/eqgame.exe" match."""
    return PureWindowsPath(name.lstrip("/\\"))


def _safe_relative(name: str, prefix: PureWindowsPath) -> PureWindowsPath:
    """Strip the EQ folder from a path, so "RoF2/uifiles/a.xml" becomes "uifiles/a.xml", refusing ".." and drive letters."""
    path = _member_path(name)
    if any(part == ".." or ":" in part for part in path.parts):
        raise ProvisionError(
            f"This archive holds a file name that would write outside the new folder: {name}"
        )
    return path.relative_to(prefix)


def _under(path: PureWindowsPath, prefix: PureWindowsPath) -> bool:
    """True when the path sits inside the prefix folder, ignoring case."""
    return path != prefix and path.is_relative_to(prefix)


def _only_eq_folder(folders: Iterable[PureWindowsPath], source: Path, top_label: str) -> PureWindowsPath:
    """Return the one folder in the source that holds eqgame.exe, like "RoF2/client"."""
    roots = list(dict.fromkeys(folders))  # one per folder whatever its case, first spelling kept
    if not roots:
        raise ProvisionError(
            f"There's no {laa.EQGAME_EXE} anywhere in {source}, so it isn't a RoF2 copy."
        )
    if len(roots) > 1:
        names = ["/".join(root.parts) or top_label for root in sorted(roots)]
        listed = "\n".join(f"  {name}" for name in names)
        raise ProvisionError(
            f"{source} holds more than one EverQuest folder, so redfetch doesn't know "
            f"which one to copy:\n{listed}"
        )
    return roots[0]


def context_for(slug: str, env: str, *, eqpath: str, label: str = "",
                patcher_url: str = "", patcher_exe: str = "") -> servers.ServerContext:
    """Return a known server's stored settings, or build them from the given values for a new one."""
    if slug in servers.list_servers(env):
        return servers.server_context(slug, env, eqpath=eqpath)
    return servers.ServerContext(
        label=label or slug,
        eqpath=eqpath,
        patcher_url=patcher_url,
        patcher_exe=patcher_exe,
    )


def scan_source(source: Path, kind: SourceKind) -> SourcePlan:
    """Find the EverQuest folder inside the source and measure what we'd copy."""
    if kind is SourceKind.ZIP:
        return _scan_zip(source)
    if kind is SourceKind.ISO:
        return _scan_iso(source)
    return _scan_tree(source)


def _scan_zip(source: Path) -> SourcePlan:
    try:
        with ZipFile(source) as archive:
            members = [(_member_path(info.filename), info) for info in archive.infolist()]
    except (BadZipFile, OSError) as exc:
        raise ProvisionError(f"Couldn't read {source.name}: {exc}") from exc

    eqgame_folders = (
        path.parent for path, info in members
        if not info.is_dir() and path.name.lower() == laa.EQGAME_EXE
    )
    prefix = _only_eq_folder(eqgame_folders, source, "(the top level of the archive)")

    files = [info for path, info in members if not info.is_dir() and _under(path, prefix)]
    for info in files:  # only the files we'd copy need to be readable
        if info.flag_bits & 0x1:
            raise ProvisionError(
                f"{source.name} is password-protected, so redfetch can't copy from it."
            )
        if info.compress_type not in _ZIP_METHODS:
            method = zipfile.compressor_names.get(info.compress_type, f"method {info.compress_type}")
            raise ProvisionError(
                f"{source.name} is compressed with {method}, which redfetch can't read."
            )
    return SourcePlan(SourceKind.ZIP, prefix, sum(info.file_size for info in files), len(files))


def _iso_name(name: str) -> str:
    """Strip the version a disc adds to file names, turning "EQGAME.EXE;1" into "EQGAME.EXE"."""
    stem = name.split(";", 1)[0]
    return stem.removesuffix(".") or stem


def _iso_path(dirpath: str, name: str) -> str:
    return f"{dirpath.rstrip('/')}/{name}"


@contextmanager
def _open_iso(source: Path):
    image = pycdlib.PyCdlib()
    image.open(str(source))
    try:
        if image.has_udf():
            yield image, image.get_udf_facade()
        elif image.has_joliet():
            yield image, image.get_joliet_facade()
        elif image.has_rock_ridge():
            yield image, image.get_rock_ridge_facade()
        else:
            yield image, image.get_iso9660_facade()
    finally:
        image.close()


def _refuse_if_short(source: Path, image) -> None:
    """Raise when the iso file is smaller than its own header says it should be."""
    declared = image.pvd.space_size * image.pvd.logical_block_size()
    if declared > source.stat().st_size:
        raise ProvisionError(_DAMAGED_ISO.format(name=source.name))


def _scan_iso(source: Path) -> SourcePlan:
    try:
        with _open_iso(source) as (image, facade):
            _refuse_if_short(source, image)
            walked = [(dirpath, filenames) for dirpath, _dirs, filenames in facade.walk("/")]
            eqgame_folders = (
                _member_path(dirpath) for dirpath, filenames in walked
                if any(_iso_name(name).lower() == laa.EQGAME_EXE for name in filenames)
            )
            prefix = _only_eq_folder(eqgame_folders, source, "(the top level of the disc)")

            total = 0
            count = 0
            for dirpath, filenames in walked:
                if not _member_path(dirpath).is_relative_to(prefix):
                    continue
                for name in filenames:
                    length = facade.get_record(_iso_path(dirpath, name)).get_data_length()
                    if length < 0:  # pycdlib's length for a file starting past the end of a cut-off iso
                        raise ProvisionError(_DAMAGED_ISO.format(name=source.name))
                    total += length
                    count += 1
    except ProvisionError:
        raise
    except Exception as exc:
        raise ProvisionError(f"Couldn't read {source.name}: {exc}") from exc
    return SourcePlan(SourceKind.ISO, prefix, total, count)


def _scan_tree(source: Path) -> SourcePlan:
    # Unlike a zip or disc, a folder isn't searched: eqgame.exe must be right in it.
    if not detecteq.is_valid_eq_dir(str(source)):
        raise ProvisionError(
            f"There's no {laa.EQGAME_EXE} in {source}, so it isn't a RoF2 copy. "
            f"Point redfetch at the folder that holds {laa.EQGAME_EXE} itself."
        )
    total = 0
    count = 0
    for dirpath, _dirnames, filenames in source.walk():
        for name in filenames:
            try:
                total += (dirpath / name).stat().st_size
            except OSError:
                continue
            count += 1
    return SourcePlan(SourceKind.TREE, source, total, count)


#
# checks before anything is written
#

def validate_destination(destination: Path, source: Path) -> None:
    """Refuse a destination that already has files in it or overlaps the clean source."""
    if utils.paths_overlap(str(source), str(destination)):
        raise ProvisionError(
            "The new folder can't be inside your clean RoF2 copy, or the other way "
            "around. Pick somewhere else."
        )
    if not destination.exists():
        return
    if not destination.is_dir():
        raise ProvisionError(f"{destination} is a file, so it can't be an EverQuest folder.")
    try:
        occupied = any(destination.iterdir())
    except OSError as exc:
        raise ProvisionError(f"Couldn't read {destination}: {exc}") from exc
    if occupied:
        raise ProvisionError(
            f"{destination} already has files in it. If that's an EverQuest install, add "
            'it with "use an existing folder" instead.'
        )


def check_free_space(plan: SourcePlan, destination: Path) -> None:
    """Refuse before copying when the volume can't hold the result."""
    needed = plan.total_bytes + FREE_SPACE_CUSHION
    # The destination may not exist yet, so ask the nearest folder that does.
    parent = _nearest_existing(destination.parent)
    try:
        free = shutil.disk_usage(parent).free
    except OSError as exc:
        raise ProvisionError(f"Couldn't check the free space in {parent}: {exc}") from exc
    if free < needed:
        raise ProvisionError(
            f"There isn't enough room in {parent}: this needs {decimal(needed)} "
            f"free, and only {decimal(free)} is available."
        )


def _nearest_existing(path: Path) -> Path:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return path


#
# materializing
#

def materialize(source: Path, plan: SourcePlan, destination: Path, *,
                progress: ProgressCallback | None = None,
                cancelled: Callable[[], bool] | None = None) -> None:
    """Copy the source's EverQuest folder to the destination, leaving nothing behind if it fails."""
    tick = _ticker(plan.total_bytes, progress)
    is_cancelled = cancelled or (lambda: False)

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ProvisionError(f"Couldn't create {destination.parent}: {exc}") from exc
    download.sweep_stale_dirs(destination.parent, TEMP_PREFIX)
    try:
        work_dir = Path(tempfile.mkdtemp(dir=destination.parent, prefix=TEMP_PREFIX))
    except OSError as exc:
        raise ProvisionError(f"Couldn't write to {destination.parent}: {exc}") from exc

    try:
        if plan.kind is SourceKind.ZIP:
            _copy_from_zip(source, plan, work_dir, tick, is_cancelled)
        elif plan.kind is SourceKind.ISO:
            _copy_from_iso(source, plan, work_dir, tick, is_cancelled)
        else:
            _copy_from_tree(plan, work_dir, tick, is_cancelled)
        _swap_into_place(work_dir, destination)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _ticker(total: int, progress: ProgressCallback | None):
    """Make the function each copy calls to count its bytes and report progress."""
    done = 0
    last = 0.0

    def tick(label: str, count: int) -> None:
        nonlocal done, last
        done += count
        if not progress:
            return
        now = time.monotonic()
        if done < total and now - last < _TICK_SECONDS:
            return
        last = now
        progress(label, min(done / total, 1.0) if total else None)

    return tick


def _copy_stream(reader, writer, label: str, tick, is_cancelled) -> int:
    copied = 0
    while True:
        if is_cancelled():
            raise ProvisionCancelled("Setup was cancelled, so nothing was created.")
        chunk = reader.read(_COPY_CHUNK)
        if not chunk:
            return copied
        writer.write(chunk)
        copied += len(chunk)
        tick(label, len(chunk))


def _copy_from_zip(source: Path, plan: SourcePlan, work_dir: Path, tick, is_cancelled) -> None:
    prefix = plan.root
    try:
        with ZipFile(source) as archive:
            for info in archive.infolist():
                if not _under(_member_path(info.filename), prefix):
                    continue  # a homemade zip can hold other things next to the game
                relative = _safe_relative(info.filename, prefix).parts
                target = work_dir.joinpath(*relative)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as reader, open(target, "wb") as writer:
                    _copy_stream(reader, writer, relative[-1], tick, is_cancelled)
    except (BadZipFile, zlib.error) as exc:
        raise ProvisionError(f"{source.name} is damaged, so nothing was created: {exc}") from exc
    except (OSError, RuntimeError, NotImplementedError) as exc:
        raise ProvisionError(f"Couldn't copy from {source.name}: {exc}") from exc


def _copy_from_iso(source: Path, plan: SourcePlan, work_dir: Path, tick, is_cancelled) -> None:
    prefix = plan.root
    try:
        with _open_iso(source) as (_image, facade):
            for dirpath, _dirs, filenames in facade.walk("/"):
                if not _member_path(dirpath).is_relative_to(prefix):
                    continue  # a homemade disc can hold other things next to the game
                target_dir = work_dir.joinpath(*_safe_relative(dirpath, prefix).parts)
                target_dir.mkdir(parents=True, exist_ok=True)
                for name in sorted(filenames):
                    full = _iso_path(dirpath, name)
                    leaf = _iso_name(_safe_relative(full, prefix).name)
                    length = facade.get_record(full).get_data_length()
                    with facade.open_file_from_iso(full) as reader, \
                            open(target_dir / leaf, "wb") as writer:
                        copied = _copy_stream(reader, writer, leaf, tick, is_cancelled)
                    if copied != length:
                        raise ProvisionError(_DAMAGED_ISO.format(name=source.name))
    except ProvisionError:
        raise  # cancelling included
    except Exception as exc:
        raise ProvisionError(f"Couldn't copy from {source.name}: {exc}") from exc


def _copy_from_tree(plan: SourcePlan, work_dir: Path, tick, is_cancelled) -> None:
    root = plan.root
    try:
        for dirpath, _dirnames, filenames in root.walk():
            target_dir = work_dir / dirpath.relative_to(root)
            target_dir.mkdir(parents=True, exist_ok=True)
            for name in sorted(filenames):
                # Content only, never copystat: a DVD source would make everything read-only.
                with open(dirpath / name, "rb") as reader, \
                        open(target_dir / name, "wb") as writer:
                    _copy_stream(reader, writer, name, tick, is_cancelled)
    except OSError as exc:
        raise ProvisionError(f"Couldn't copy from {root}: {exc}") from exc


@retry(
    retry=retry_if_exception_type(PermissionError),
    stop=stop_after_attempt(10),
    wait=wait_fixed(0.3),
    reraise=True,
)
def _rename_with_retry(work_dir: Path, destination: Path) -> None:
    # Windows sometimes refuses a folder rename for a moment.
    os.rename(work_dir, destination)


def _swap_into_place(work_dir: Path, destination: Path) -> None:
    """Rename the finished work folder to the destination, replacing an empty folder if one is there."""
    try:
        if destination.exists():
            os.rmdir(destination)
        _rename_with_retry(work_dir, destination)
    except OSError as exc:
        raise ProvisionError(f"Couldn't move the new folder into {destination}: {exc}") from exc


#
# the finish chain
#

async def provision(slug: str, *, env: str, source: str, destination: str,
                    label: str = "", patcher_url: str = "", patcher_exe: str = "",
                    progress: ProgressCallback | None = None,
                    cancelled: Callable[[], bool] | None = None) -> ProvisionResult:
    """Build a new server's EverQuest folder from the clean RoF2 source, then add the server.

    A failure before the folder is in place leaves nothing behind. After that, patcher and
    4GB failures come back as notices, since the user can redo both from the TUI.
    """
    dest_path = Path(destination)
    if str(dest_path) == ".":  # Path("") is "." too: both mean the current folder
        raise ProvisionError("The new EverQuest folder needs a destination.")

    kind = check_source(source)
    source_path = Path(source)
    ctx = context_for(
        slug, env, eqpath=str(dest_path), label=label, patcher_url=patcher_url,
        patcher_exe=patcher_exe,
    )
    validate_destination(dest_path, source_path)

    _report(progress, f"Reading {source_path.name or source_path}")
    plan = await asyncio.to_thread(scan_source, source_path, kind)
    check_free_space(plan, dest_path)

    await asyncio.to_thread(
        materialize, source_path, plan, dest_path, progress=progress, cancelled=cancelled
    )
    _report(progress, FINISHING_LABEL)

    notices: list[str] = []
    if patcher.has_download(ctx):
        _report(progress, f"Installing the {ctx.label} patcher")
        try:
            await patcher.install(ctx)
        except patcher.PatcherError as exc:
            notices.append(f"Couldn't install the {ctx.label} patcher: {exc}")

    # After the patcher, which may bring its own eqgame.exe.
    _report(progress, "Turning on the 4GB allowance")
    try:
        await asyncio.to_thread(laa.enable, str(dest_path))
    except laa.LaaError as exc:
        notices.append(f"Couldn't turn on the 4GB allowance: {exc}")

    if utils.dx9_notice_wanted():
        notices.append(
            "DirectX 9 wasn't detected on your computer, which EverQuest needs. "
            f"Get it from Microsoft: {utils.DX9_INSTALLER_URL}"
        )

    servers.add_server(
        slug, env=env, eqpath=str(dest_path), label=label, patcher_url=patcher_url,
        patcher_exe=patcher_exe,
    )
    return ProvisionResult(dest_path, tuple(notices))


def _report(progress: ProgressCallback | None, label: str) -> None:
    if progress:
        progress(label, None)


def default_destination(slug: str) -> str:
    """The folder a new server gets unless the user picks one, like "<download folder>\\EverQuest_<slug>"."""
    download_folder = str(config.settings.from_env(SOURCE_ENV).get("DOWNLOAD_FOLDER") or "")
    return os.path.normpath(os.path.join(download_folder, f"EverQuest_{slug}"))
