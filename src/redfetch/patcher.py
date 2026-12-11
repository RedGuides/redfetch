"""Download a server's own patcher program."""
# standard
import asyncio
import glob
import os
import shutil
import tempfile
import zlib
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

# third-party
import httpx

# local
from redfetch import download
from redfetch import net
from redfetch.servers import ServerContext, is_bare_file_name


# Work dirs live in the EQ folder, so they need a name we can recognize as ours.
TEMP_PREFIX = ".redfetch-patcher-"


class PatcherError(Exception):
    """A bootstrap failure whose message is written for the user."""


def has_download(ctx: ServerContext) -> bool:
    """True when redfetch can fetch the patcher: a link plus the name to save it as."""
    return bool(ctx.patcher_url and ctx.patcher_exe)


def patcher_path(ctx: ServerContext) -> Path:
    """Where this server's patcher lives once installed."""
    if not ctx.eqpath.strip():
        raise PatcherError(f"{ctx.label} has no EverQuest folder set.")
    if not is_bare_file_name(ctx.patcher_exe):  # a hand-edited settings file can hold anything
        raise PatcherError(
            f"The {ctx.label} patcher file name {ctx.patcher_exe!r} isn't a bare file name."
        )
    return Path(ctx.eqpath) / ctx.patcher_exe


def is_installed(ctx: ServerContext) -> bool:
    """True when the patcher is already on disk."""
    try:
        return patcher_path(ctx).is_file()
    except PatcherError:
        return False  # an entry we can't resolve can't be installed either


async def install(ctx: ServerContext) -> Path:
    """Fetch and install this server's patcher, returning where it landed.

    Every failure raises PatcherError carrying a message meant for the user.
    """
    target = patcher_path(ctx)
    if target.is_file():
        return target
    eqpath = Path(ctx.eqpath)
    if not eqpath.is_dir():
        raise PatcherError(f"The {ctx.label} EverQuest folder isn't there: {ctx.eqpath}")

    if not _is_zip_url(ctx.patcher_url):
        # Downloads land in a temp file first, so a partial one never counts as installed.
        await _fetch(ctx, target)
        return target

    download.sweep_stale_dirs(eqpath, TEMP_PREFIX)
    try:
        # In the EQ folder so the final move is a rename on the same drive.
        work_dir = Path(tempfile.mkdtemp(dir=eqpath, prefix=TEMP_PREFIX))
    except OSError as exc:
        raise PatcherError(f"Couldn't write to the {ctx.label} EverQuest folder: {exc}") from exc

    archive = work_dir / "patcher.zip"
    try:
        await _fetch(ctx, archive)
    except BaseException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    # The thread removes work_dir itself, because cancelling this await doesn't stop it.
    await asyncio.to_thread(_unpack_and_clean, ctx, archive, work_dir, target)
    return target


def _unpack_and_clean(ctx: ServerContext, archive: Path, work_dir: Path, target: Path) -> None:
    """Unzip the download, move its files into the EQ folder, then delete the work folder."""
    try:
        payload = work_dir / "payload"
        _extract_patcher_zip(archive, payload)
        root = _payload_root(ctx, payload, target.name)
        _move_payload_into_place(root, target.parent, target.name)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _is_zip_url(url: str) -> bool:
    """True when the link's path ends in .zip, like "https://host/patcher.zip?v=3"."""
    # Not is_zipfile(): self-extracting installers pass it too.
    return urlsplit(url).path.lower().endswith(".zip")


async def _fetch(ctx: ServerContext, dest: Path) -> None:
    """Download the patcher URL to *dest* with no credentials attached."""
    try:
        async with net.new_unauth_client() as client:
            ok = await download.download_file_async(client, ctx.patcher_url, dest)
    except httpx.HTTPStatusError as exc:
        raise PatcherError(_http_status_message(ctx, exc)) from exc
    except httpx.HTTPError as exc:
        raise PatcherError(f"Couldn't reach the {ctx.label} website: {exc}") from exc
    except OSError as exc:
        raise PatcherError(f"Couldn't save the {ctx.label} patcher: {exc}") from exc
    if not ok:
        raise PatcherError(f"The download from the {ctx.label} website didn't finish.")


def _http_status_message(ctx: ServerContext, exc: httpx.HTTPStatusError) -> str:
    status = exc.response.status_code
    # Emu sites behind Cloudflare sometimes block a user's IP. A 403 from any other
    # host, like GitHub, is a plain error.
    if status != 403 or exc.response.headers.get("server") != "cloudflare":
        return f"The {ctx.label} website returned an error ({status})."
    message = (
        f"The {ctx.label} website is blocking your connection "
        "(their bot protection flags some IPs — VPNs especially)."
    )
    if ctx.guide:
        message += f" See their setup guide: {ctx.guide}"
    return message


def _payload_root(ctx: ServerContext, payload: Path, exe_name: str) -> Path:
    """Find the folder to install from: the zip's root, or the subfolder holding the exe."""
    if (payload / exe_name).is_file():
        return payload
    # Escaped: brackets are legal in a file name but are wildcards to rglob.
    found = next((p for p in payload.rglob(glob.escape(exe_name)) if p.is_file()), None)
    if found is None:
        # Verified before anything moves, so a wrong archive installs nothing at all.
        raise PatcherError(
            f"The {ctx.label} download didn't contain {exe_name}, so nothing was installed."
        )
    return found.parent


def _extract_patcher_zip(zip_path: Path, dest: Path) -> None:
    """Extract a patcher zip into *dest*, a scratch folder that gets deleted afterwards."""
    # Not download.extract_and_discard_zip: that one swaps files onto a live install.
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with ZipFile(zip_path) as archive:
            limit_error = download.check_zip_limits(archive.infolist())
            if limit_error:
                raise PatcherError(f"This patcher download looks wrong: {limit_error}")
            archive.extractall(dest)  # keeps "..", drive and leading-slash names inside dest
    except (BadZipFile, zlib.error) as exc:  # bad CRC raises BadZipFile; a truncated deflate raises zlib.error
        raise PatcherError(f"The patcher download is corrupt: {exc}") from exc
    except OSError as exc:
        raise PatcherError(f"Couldn't unpack the patcher download: {exc}") from exc


def _move_payload_into_place(payload: Path, eqpath: Path, exe_name: str) -> None:
    """Move the extracted payload into the EQ folder, the patcher exe last."""
    # Exe last: if the move dies partway, the patcher still reads as not installed.
    entries = sorted(payload.iterdir(), key=lambda p: os.path.normcase(p.name) == os.path.normcase(exe_name))
    for source in entries:
        destination = eqpath / source.name
        if destination.exists() and (destination.is_dir() or source.is_dir()):
            # Replacing a whole folder isn't ours to decide, and os.replace can't anyway.
            raise PatcherError(
                f"Can't install {source.name!r}: something with that name is already in {eqpath}."
            )
        try:
            source.replace(destination)
        except OSError as exc:
            raise PatcherError(f"Couldn't put {source.name!r} into {eqpath}: {exc}") from exc
