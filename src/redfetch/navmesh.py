"""
NavMesh sync module - downloads Nav mesh files listed in a manifest
"""
# standard
import os
import hashlib
import asyncio
from dataclasses import dataclass
from typing import NamedTuple

# third-party
import httpx
import aiosqlite
from hishel import AsyncSqliteStorage
from hishel.httpx import AsyncCacheClient
from pathvalidate import is_valid_filename

# local
from redfetch import config
from redfetch import net
from redfetch import servers
from redfetch.sync_types import SyncEventCallback
from redfetch.utils import get_vvmq_path, macroquest_installed
from redfetch.download import download_file_async


@dataclass
class NavMeshFile:
    """Represents a navmesh file to potentially download."""
    zone_name: str           # e.g., "gfaydark"
    filename: str            # e.g., "gfaydark.navmesh"
    download_url: str        # Full URL
    remote_hash: str         # MD5 from manifest
    local_hash: str | None = None  # MD5 of local file (if exists)

    @property
    def needs_download(self) -> bool:
        return self.local_hash is None or self.local_hash != self.remote_hash


def get_navmesh_directory() -> str | None:
    """Get the navmesh installation directory based on current environment."""
    vvmq_path = get_vvmq_path()
    if not vvmq_path:
        return None
    return os.path.join(vvmq_path, "resources", "MQ2Nav")


def is_navmesh_enabled() -> bool:
    """Navmesh downloads are opt-out."""
    try:
        return bool(config.active_settings().get("NAVMESH_DOWNLOADS"))
    except Exception:
        # unreadable config: fail closed rather than download into an unknown env
        return False


def get_manifest_url() -> str:
    """Manifest source: the active server's override, else the env's NAVMESH_MANIFEST."""
    context = servers.active_server_context(config.settings.ENV)
    return context.navmesh_manifest or \
        str(config.active_settings().get("NAVMESH_MANIFEST") or "")


def get_protected_navmeshes() -> list[str]:
    """Get list of protected navmesh filenames (case-insensitive) for current env."""
    try:
        protected = config.active_settings().PROTECTED_FILES_BY_RESOURCE.get("navmesh", [])
        return [f.lower() for f in protected]
    except Exception:
        return []


def _manifest_cache_path(db_path: str) -> str:
    """Sibling SQLite file holding hishel's manifest HTTP cache."""
    return os.path.join(os.path.dirname(db_path), "navmesh_http_cache.sqlite")


async def fetch_manifest(db_path: str, url: str) -> dict:
    """Fetch and return the navmesh manifest at *url*, bypassing any stale cache."""
    storage = AsyncSqliteStorage(database_path=_manifest_cache_path(db_path))
    async with AsyncCacheClient(timeout=30.0, storage=storage) as client:
        response = await client.get(url, headers={"Cache-Control": "no-cache"})
        response.raise_for_status()
        return response.json()


class _LocalNavmeshFile(NamedTuple):
    filename: str
    file_size: int
    mtime_ns: int


class _HashRecord(NamedTuple):
    """Row shape for the navmesh_files hash cache."""
    filename: str
    md5_hash: str
    file_size: int
    mtime_ns: int


async def get_local_navmesh_state(db_path: str, navmesh_dir: str) -> dict[str, str]:
    """ Get hash map of local navmesh file """
    result: dict[str, str] = {}

    if not os.path.exists(navmesh_dir):
        return result

    # Scan local files
    local_files: list[_LocalNavmeshFile] = []
    try:
        for entry in os.scandir(navmesh_dir):
            if entry.is_file() and entry.name.endswith(".navmesh"):
                stat = entry.stat()
                local_files.append(_LocalNavmeshFile(entry.name, stat.st_size, stat.st_mtime_ns))
    except OSError:
        return result

    if not local_files:
        return result

    # Load cached hashes from DB
    cached_records: dict[str, _HashRecord] = {}
    async with aiosqlite.connect(db_path, timeout=30.0) as conn:
        async with conn.execute(
            "SELECT filename, md5_hash, file_size, mtime_ns FROM navmesh_files"
        ) as cur:
            async for row in cur:
                rec = _HashRecord(*row)
                cached_records[rec.filename] = rec

    # Process each local file
    to_update: list[_HashRecord] = []

    for local in local_files:
        cached = cached_records.get(local.filename)
        if cached and cached.file_size == local.file_size and cached.mtime_ns == local.mtime_ns:
            # File unchanged, use cached hash
            result[local.filename] = cached.md5_hash
        else:
            # File changed or new, re-hash it
            file_path = os.path.join(navmesh_dir, local.filename)
            file_hash = _hash_file(file_path)
            if file_hash:
                result[local.filename] = file_hash
                to_update.append(_HashRecord(local.filename, file_hash, local.file_size, local.mtime_ns))

    # Update DB with new/changed hashes
    if to_update:
        async with aiosqlite.connect(db_path, timeout=30.0) as conn:
            await conn.executemany(
                """
                INSERT INTO navmesh_files (filename, md5_hash, file_size, mtime_ns)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(filename) DO UPDATE SET
                    md5_hash = excluded.md5_hash,
                    file_size = excluded.file_size,
                    mtime_ns = excluded.mtime_ns
                """,
                to_update
            )
            await conn.commit()

    return result


def _hash_file(file_path: str) -> str | None:
    """Compute MD5 hash of a file."""
    try:
        with open(file_path, "rb") as f:
            digest = hashlib.file_digest(f, "md5")
        return digest.hexdigest().lower()
    except OSError:
        return None


async def download_navmesh_file(
    client: httpx.AsyncClient,
    nm: NavMeshFile,
    navmesh_dir: str,
    db_path: str
) -> bool:
    """Download a single navmesh file."""
    file_path = os.path.join(navmesh_dir, nm.filename)

    try:
        ok = await download_file_async(
            client,
            nm.download_url,
            file_path,
            expected_md5=nm.remote_hash
        )
    except httpx.HTTPError as e:
        print(f"Couldn't download {nm.filename}: {str(e) or type(e).__name__}")
        if net.trouble(e) == "no_connection":
            raise
        return False

    if ok:
        # Update local cache in DB
        try:
            stat = os.stat(file_path)
            file_size = stat.st_size
            mtime_ns = stat.st_mtime_ns
            async with aiosqlite.connect(db_path, timeout=30.0) as conn:
                await conn.execute(
                    """
                    INSERT INTO navmesh_files (filename, md5_hash, file_size, mtime_ns)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(filename) DO UPDATE SET
                        md5_hash = excluded.md5_hash,
                        file_size = excluded.file_size,
                        mtime_ns = excluded.mtime_ns
                    """,
                    (nm.filename, nm.remote_hash, file_size, mtime_ns)
                )
                await conn.commit()
        except Exception as e:
            print(f"Warning: Failed to update navmesh cache for {nm.filename}: {e}")

    return ok


async def sync_navmeshes(
    db_path: str,
    on_event: SyncEventCallback | None = None,
) -> bool:
    """ Main entry point for navmesh sync."""
    if not is_navmesh_enabled():
        return True  # Nothing to do, not an error

    print("Checking navmesh files...")

    if not macroquest_installed():
        print("navmesh sync skipped: MacroQuest isn't installed")
        return True
    navmesh_dir = get_navmesh_directory()

    try:
        os.makedirs(navmesh_dir, exist_ok=True)
    except OSError as e:
        print(f"navmesh sync error: Could not create directory {navmesh_dir}: {e}")
        return True  # Don't fail the whole sync for navmesh issues

    manifest_url = get_manifest_url()
    if not manifest_url:
        print("navmesh sync skipped: no manifest URL configured")
        return True

    protected_meshes = get_protected_navmeshes()

    async with net.new_unauth_client() as client:
        # 1: Fetch manifest
        print(f"navmesh: manifest source {manifest_url}")
        manifest = await fetch_manifest(db_path, manifest_url)

        # 2: Get local file state
        local_state = await get_local_navmesh_state(db_path, navmesh_dir)

        # Build download list
        to_download: list[NavMeshFile] = []
        zones = manifest.get("zones", {})

        for zone_name, zone_data in zones.items():
            mesh_info = zone_data.get("files", {}).get("mesh", {})
            if not mesh_info:
                continue

            filename = f"{zone_name}.navmesh"
            download_url = mesh_info.get("link", "")
            remote_hash = mesh_info.get("hash", "").lower()

            # the zone name comes from the manifest, and "../x" would land outside the folder
            if not download_url or not remote_hash or not is_valid_filename(filename):
                continue

            # Check if file is protected
            file_path = os.path.join(navmesh_dir, filename)
            if filename.lower() in protected_meshes and os.path.exists(file_path):
                print(f"navmesh: Skipping protected mesh {filename}")
                continue

            nm = NavMeshFile(
                zone_name=zone_name,
                filename=filename,
                download_url=download_url,
                remote_hash=remote_hash,
                local_hash=local_state.get(filename),
            )

            if nm.needs_download:
                to_download.append(nm)

        if not to_download:
            print(f"All {len(zones)} navmesh files up-to-date.")
            return True

        print(f"navmesh: {len(to_download)} files to download out of {len(zones)} total")

        # Notify progress bar of additional items
        if on_event:
            on_event(("add_total", len(to_download), None))

        # Download up to 5 files at once
        semaphore = asyncio.Semaphore(5)
        lost_connection = False

        async def _download_one(nm: NavMeshFile) -> bool:
            nonlocal lost_connection
            ok = False
            async with semaphore:
                if not lost_connection:
                    print(f"navmesh: Downloading {nm.filename}...")
                    try:
                        ok = await download_navmesh_file(client, nm, navmesh_dir, db_path)
                    except httpx.TransportError:
                        lost_connection = True
            if on_event:
                on_event(("done", nm.filename, "downloaded" if ok else "error"))
            return ok

        results = await asyncio.gather(*(_download_one(nm) for nm in to_download))
        failed = results.count(False)

        if failed:
            # Files are rechecked next run.
            print(f"navmesh: {failed} meshes failed to download")
            return False

        print("All navmesh files downloaded successfully")
        return True

