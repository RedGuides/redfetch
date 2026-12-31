# standard
import os
import posixpath
import shutil
import hashlib
import stat
import sys
import time
import zlib
from collections import Counter
from contextlib import suppress
from pathlib import Path
from zipfile import BadZipFile, ZipFile, is_zipfile
import asyncio

# third-party
import httpx
import aiofiles
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential_jitter,
    retry_if_exception,
)

# local
from redfetch import config
from redfetch import net
from redfetch import utils

# ZIP safety constants
MAX_UNCOMPRESSED_SIZE = 2 * 1024 * 1024 * 1024  # 2GB limit
MAX_FILES_PER_ZIP = 60000  # Safety cap to avoid zipbombs


async def download_install_target_async(
    *,
    client: httpx.AsyncClient,
    resource_id: str,
    download_url: str,
    filename: str,
    file_hash: str | None,
    folder_path: str,
    should_flatten: bool = False,
    protected_files: list[str] | None = None,
    ui_lua_path: str | None = None,
    require_zip: bool = False,
) -> bool:
    try:
        print(f"Starting download: {filename} (ID: {resource_id})", flush=True)
        file_path = os.path.join(folder_path, filename)
        ok = await download_file_async(client, download_url, file_path, file_hash)
        if not ok:
            print(f"Download failed for resource {resource_id}.")
            return False
        if is_zipfile(file_path):
            extracted = await asyncio.to_thread(
                extract_and_discard_zip,
                file_path,
                folder_path,
                resource_id,
                should_flatten,
                protected_files,
                ui_lua_path,
            )
            if not extracted:
                print(f"Extraction failed for resource {resource_id}.")
                return False
        elif require_zip:  # a link has no hash, so an error page would otherwise count as installed
            _remove_if_exists(file_path)
            print(f"Download for resource {resource_id} isn't a zip file; nothing was installed.")
            return False
        return True
    except httpx.HTTPError as e:
        print(f"Couldn't download {filename} (resource {resource_id}): {str(e) or type(e).__name__}")
        if net.trouble(e) == "no_connection":
            raise  # The queue decides whether to stop based on the host.
        return False


# The waits add up to 15-18 seconds, excluding time spent on requests.
@retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential_jitter(initial=1, max=8),
    retry=retry_if_exception(net.is_transient),
    reraise=True,
)
async def download_file_async(
    client: httpx.AsyncClient,
    download_url: str,
    file_path: str,
    expected_md5: str | None = None,
) -> bool:
    """
    Download a file to disk using an async flow:
      1. open HTTP stream
      2. stream body into a temp file with async for / await
      3. optionally verify MD5
      4. atomically move temp file into place
    """
    os.makedirs(os.path.dirname(file_path), exist_ok=True)

    hasher = hashlib.md5() if expected_md5 else None
    tmp_path = None

    try:
        async with client.stream(
            "GET",
            download_url,
            timeout=httpx.Timeout(60.0, connect=10.0),
            follow_redirects=True,
        ) as resp:
            resp.raise_for_status()
            _ensure_disk_space(resp, file_path)

            # Core async loop lives in a small helper
            tmp_path = await _stream_to_tempfile(resp, file_path, hasher)

        if expected_md5 and hasher:
            if not _hash_matches(hasher, expected_md5, file_path):
                return False

        if tmp_path is None:
            return False

        try:
            displaced = _swap_into_place(tmp_path, file_path)
        except PermissionError:
            _report_locked_target(file_path)
            return False
        except OSError as e:
            print(f"Could not update {os.path.basename(file_path)}: {e}")
            _remove_if_exists(tmp_path)
            return False
        if displaced:
            print(f"Staged update for {os.path.basename(file_path)}; applies on next launch.")
        print(f"Downloaded file {file_path}")
        return True
    finally:
        if tmp_path:
            _remove_if_exists(tmp_path)


def _ensure_disk_space(resp, file_path: str) -> None:
    """Disk space guard using Content-Length when available."""
    content_length = resp.headers.get("Content-Length")
    if content_length is None or not content_length.isdigit():
        return

    expected_size = int(content_length)
    target_dir = os.path.dirname(file_path)
    free_bytes = shutil.disk_usage(target_dir).free
    # Require a 100MB cushion
    if free_bytes < expected_size + 100 * 1024 * 1024:
        raise OSError(f"Insufficient disk space for download: need ~{expected_size} bytes")


async def _stream_to_tempfile(resp, file_path: str, hasher) -> str:
    """Stream HTTP body into a temp file."""
    tmp_dir = os.path.dirname(file_path)
    tmp_path = None

    try:
        async with aiofiles.tempfile.NamedTemporaryFile("wb", delete=False, dir=tmp_dir) as tmp:
            tmp_path = tmp.name

            async for chunk in resp.aiter_bytes(chunk_size=262_144):
                if not chunk:
                    continue

                if hasher:
                    hasher.update(chunk)

                await tmp.write(chunk)

        return tmp_path
    except Exception:
        # Clean up any partially written temp file on error
        if tmp_path:
            _remove_if_exists(tmp_path)
        raise


def _hash_matches(hasher, expected_md5: str, file_path: str) -> bool:
    """Return True when the computed MD5 matches *expected_md5*."""
    actual = hasher.hexdigest().lower()
    expected = expected_md5.strip().lower()

    if actual == expected:
        return True

    print(f"MD5 mismatch for {os.path.basename(file_path)}")
    print(f"  Expected: {expected}")
    print(f"  Got:      {actual}")
    return False


#
# zip functions
#


def check_zip_limits(infos) -> str | None:
    """Why a zip is too big to unpack, or None; guards against zip bombs."""
    if len(infos) > MAX_FILES_PER_ZIP:
        return f"ZIP has too many files ({len(infos)} > {MAX_FILES_PER_ZIP})."
    total_uncompressed_size = sum(zinfo.file_size for zinfo in infos)
    if total_uncompressed_size > MAX_UNCOMPRESSED_SIZE:
        return f"Total uncompressed size {total_uncompressed_size} exceeds the 2GB limit."
    return None


def extract_and_discard_zip(
    zip_path, extract_to, resource_id, should_flatten=False, protected_files=None, ui_lua_path=None
) -> bool:
    try:
        zip_size = os.path.getsize(zip_path)
        if zip_size > MAX_UNCOMPRESSED_SIZE:
            print(f"ZIP file {zip_path} exceeds the 2GB size limit. Extraction aborted.")
            return False

        with ZipFile(zip_path, "r") as zip_ref:
            infos = zip_ref.infolist()
            limit_error = check_zip_limits(infos)
            if limit_error:
                print(f"{limit_error} Extraction aborted.")
                return False

            total_uncompressed_size = sum(zinfo.file_size for zinfo in infos)
            try:
                free_bytes = shutil.disk_usage(extract_to).free
                if free_bytes < total_uncompressed_size + 500 * 1024 * 1024:
                    print("Insufficient disk space for extraction. Extraction aborted.")
                    return False
            except Exception:
                pass

            if protected_files is None:
                protected_files = config.active_settings().PROTECTED_FILES_BY_RESOURCE.get(resource_id, [])
            sweep_stale_swap_files(extract_to)
            try:
                if should_flatten:
                    extract_flattened(zip_ref, extract_to, protected_files)
                else:
                    extract_with_structure(zip_ref, extract_to, protected_files, ui_lua_path)
            except (BadZipFile, zlib.error) as e:  # bad CRC raises BadZipFile; truncated deflate raises zlib.error
                print(f"ZIP integrity check failed: {e}. Extraction aborted.")
                return False
            return True
    finally:
        delete_zip_file(zip_path)


def extract_flattened(zip_ref, extract_to, protected_files):
    print(f"Flattening extraction to {extract_to}")
    protected_files_lower = {f.lower() for f in protected_files}
    pairs = []
    for member in zip_ref.infolist():
        filename = os.path.basename(member.filename)
        if not filename:
            continue
        target_path = os.path.join(extract_to, filename)
        normalized_path = os.path.normpath(target_path)
        if is_protected(filename, normalized_path, protected_files, protected_files_lower):
            print(f"Skipping protected file {filename}")
            continue
        if utils.is_safe_path(extract_to, normalized_path):
            pairs.append((member, normalized_path))
        else:
            print(f"Skipping unsafe file {member.filename}")
    _extract_members_staged(zip_ref, pairs)


def _ui_route(name: str, uifiles: str, lua_path: str) -> tuple[str, str] | None:
    """Picks the folder and path for one UI zip entry. None skips it, as for default/ and loose files."""
    parts = posixpath.normpath(name).split("/")
    top = parts[0].casefold()
    loose = len(parts) == 1 and not name.endswith("/")
    if loose or top in ("", "..", "default"):  # skip loose files and default dir
        return None
    if top == "macroquest":
        if len(parts) > 2 and parts[1].casefold() == "lua":
            return lua_path, "/".join(parts[2:])
        return None
    path = "/".join(parts)
    # asks the disk, because Windows also opens default as "Default."
    if utils.is_safe_path(os.path.join(uifiles, "default"), os.path.join(uifiles, path)):
        return None
    return uifiles, path


def extract_with_structure(zip_ref, extract_to, protected_files, ui_lua_path=None):
    print(f"Extracting with structure to {extract_to}")
    protected_files_lower = {f.lower() for f in protected_files}
    pairs = []
    skipped = Counter()
    for member in zip_ref.infolist():
        base, name = extract_to, member.filename
        if ui_lua_path is not None:  # a UI zip
            route = _ui_route(name, extract_to, ui_lua_path)
            if route is None:
                if not member.is_dir():
                    top, nested, _ = name.partition("/")
                    skipped[top if nested else "loose files"] += 1
                continue
            base, name = route
        normalized_path = os.path.normpath(os.path.join(base, name))
        if not utils.is_safe_path(base, normalized_path):
            print(f"Skipping unsafe file {member.filename}")
            continue
        if is_protected(os.path.basename(name), normalized_path, protected_files, protected_files_lower):
            print(f"Skipping protected file {member.filename}")
            continue
        if member.is_dir():
            os.makedirs(normalized_path, exist_ok=True)
            continue
        pairs.append((member, normalized_path))
    _extract_members_staged(zip_ref, pairs)
    for top, count in skipped.items():
        print(f"Skipped {top} ({count} file{'s' if count != 1 else ''})")


def _extract_members_staged(zip_ref, pairs) -> None:
    """Stage every member to a sibling ``.rfnew``, then swap all in."""
    # duplicate targets, last member wins
    fold = str.lower if sys.platform == "darwin" else os.path.normcase
    deduped = {fold(target): (member, target) for member, target in pairs}
    staged = []  # (tmp_path, target_path)
    try:
        for member, target_path in deduped.values():
            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            if _member_matches_disk(zip_ref, member, target_path):
                continue
            # sibling temp: same volume, so the swap is an atomic rename
            tmp_path = target_path + ".rfnew"
            try:
                with zip_ref.open(member) as source, open(tmp_path, "wb") as target:
                    shutil.copyfileobj(source, target)
            except BaseException:
                _remove_if_exists(tmp_path)
                raise
            staged.append((tmp_path, target_path))
    except BaseException as e:  # cancellation must clean up too
        for tmp_path, _ in staged:
            _remove_if_exists(tmp_path)
        if isinstance(e, Exception):
            print(f"Extraction failed while staging; no files were changed: {e}")
        raise

    failed = []
    for tmp_path, target_path in staged:
        try:
            displaced = _swap_into_place(tmp_path, target_path)
        except PermissionError:
            _report_locked_target(target_path)
            failed.append(target_path)
            continue
        except OSError as e:  # e.g. AV quarantined the .rfnew; don't abort the rest
            print(f"Could not update {os.path.basename(target_path)}: {e}")
            _remove_if_exists(tmp_path)
            failed.append(target_path)
            continue
        if displaced:
            print(f"Staged update for {os.path.basename(target_path)}; applies on next launch.")
    if failed:
        names = ", ".join(os.path.basename(path) for path in failed)
        raise OSError(f"Could not update file(s): {names}")


def _swap_into_place(tmp_path: str, target_path: str) -> bool:
    """On Windows, files that are in use (like loaded executables) can't be overwritten directly.
    Instead, we rename the locked file out of the way and put the new one in its place."""
    try:
        os.replace(tmp_path, target_path)
        return False
    except PermissionError:
        pass

    if os.path.isdir(target_path):
        # a directory shadowing a file member
        _remove_if_exists(tmp_path)
        raise IsADirectoryError(f"Target is a directory: {target_path}")

    # a read-only target fails the same way a locked one does
    cleared_readonly = _clear_readonly(target_path)
    if cleared_readonly:
        try:
            os.replace(tmp_path, target_path)
            return False
        except PermissionError:
            pass

    old_path = _displacement_path(target_path)
    try:
        os.replace(target_path, old_path)
    except PermissionError:
        if cleared_readonly:
            _restore_readonly(target_path)
        _remove_if_exists(tmp_path)
        raise
    _mark_fresh(old_path)  # rename kept the old mtime; a concurrent sweep would eat it
    try:
        os.replace(tmp_path, target_path)
    except BaseException:
        # roll back so the target never goes missing
        try:
            os.replace(old_path, target_path)
        except OSError:
            pass
        else:
            if cleared_readonly:
                _restore_readonly(target_path)
        _remove_if_exists(tmp_path)
        raise
    return True


def _displacement_path(target_path: str) -> str:
    """Pick a free name for the displaced old file."""
    for n in range(1000):
        candidate = f"{target_path}.rfold{n or ''}"
        _remove_if_exists(candidate)
        if not os.path.exists(candidate):
            return candidate
    return candidate  # 1000 stuck generations: let the swap fail loudly


def _member_matches_disk(zip_ref, member, target_path: str) -> bool:
    """checks if the file on disk matches the zip member, to skip the swap"""
    try:
        if not os.path.isfile(target_path) or os.path.getsize(target_path) != member.file_size:
            return False
        crc = 0
        with open(target_path, "rb") as existing:
            for chunk in iter(lambda: existing.read(262_144), b""):
                crc = zlib.crc32(chunk, crc)
        return crc == member.CRC
    except OSError:
        return False


def _clear_readonly(path: str) -> bool:
    """True if *path* was read-only and the attribute was cleared."""
    try:
        if os.access(path, os.W_OK):
            return False
        os.chmod(path, stat.S_IWRITE)
        return True
    except OSError:
        return False


def _restore_readonly(path: str) -> None:
    """Put back a read-only bit we cleared for a swap that then failed."""
    with suppress(OSError):
        os.chmod(path, stat.S_IREAD)


def _mark_fresh(path: str) -> None:
    """Stamp now so the mtime sweep guard sees an in-flight file, not stale debris."""
    with suppress(OSError):
        os.utime(path)


def _remove_if_exists(path: str) -> None:
    try:
        os.remove(path)
    except PermissionError:
        # the read-only bit survives displacement renames and blocks deletion
        try:
            os.chmod(path, stat.S_IWRITE)
            os.remove(path)
        except OSError:
            pass
    except OSError:
        pass


_STALE_DEBRIS_AGE = 3600  # seconds


def sweep_stale_swap_files(directory: str) -> None:
    """Recursively remove .rfnew/.rfold debris left by prior runs."""
    cutoff = time.time() - _STALE_DEBRIS_AGE
    root = Path(directory)
    # rglob does not interpret glob wildcards within directory names, e.g. "Very[Vanilla]MQ" is matched literally
    for pattern in ("*.rfnew", "*.rfold*"):
        for path in root.rglob(pattern):
            try:
                if os.path.getmtime(path) >= cutoff:
                    continue
            except OSError:
                continue
            _remove_if_exists(str(path))


def sweep_stale_update_debris() -> None:
    """Sweep .rfnew/.rfold debris across install dirs at session start."""
    for get_path in (utils.get_vvmq_path, utils.get_myseq_path, utils.get_current_download_folder):
        with suppress(Exception):
            path = get_path()
            if path and os.path.isdir(path):
                sweep_stale_swap_files(path)


def sweep_stale_dirs(parent: Path, prefix: str) -> None:
    """Delete work folders over an hour old that a crashed run left behind, like ".redfetch-patcher-ab12cd"."""
    cutoff = time.time() - _STALE_DEBRIS_AGE
    for stale in parent.glob(f"{prefix}*"):
        with suppress(OSError):  # another run may have removed it already
            if stale.stat().st_mtime < cutoff:
                shutil.rmtree(stale, ignore_errors=True)


def _report_locked_target(target_path: str) -> None:
    """Friendly report for swap failure."""
    file_name = os.path.basename(target_path)
    folder_path = os.path.dirname(target_path)
    print(
        "\n".join(
            [
                f"\nPermission Error: Unable to update {file_name}",
                "\nThe file is held open by another program and can't be replaced.",
                "\nPossible solutions:",
                "1. Close the program holding it open (e.g. one keeping a database file open)",
                "2. Change the installation directory in settings to a location you own",
                f"3. Manually set write permissions on: {folder_path}",
            ]
        )
    )


def delete_zip_file(zip_path):
    try:
        os.remove(zip_path)
    except PermissionError as e:
        print(f"PermissionError: Unable to delete zip file {zip_path}. Error: {e}")


#
# utility functions
#


def is_protected(filename, target_path, protected_files, protected_files_lower):
    # Overwrite protection for specified files
    filename_lower = filename.lower()
    if filename_lower in protected_files_lower and os.path.exists(target_path):
        # Retrieve the original filename case for message consistency
        original_filename = next((f for f in protected_files if f.lower() == filename_lower), filename)
        print(f"Protected {original_filename}, skipping extraction.")
        return True
    return False
