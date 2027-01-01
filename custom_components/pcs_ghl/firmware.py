"""Read the official GHL firmware manifest and check newer public files."""
# pyright: reportMissingImports=false

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from aiohttp import ClientError, ClientSession, ClientTimeout

from .const import (
    FIRMWARE_DEVICE_TYPES,
    FIRMWARE_DOWNLOAD_URL,
    FIRMWARE_HTTP_TIMEOUT_SECONDS,
    FIRMWARE_MANIFEST_URL,
    FIRMWARE_MIN_AGE_DAYS,
    FIRMWARE_VERSION_LOOKAHEAD,
)


class GHLFirmwareError(Exception):
    """The online firmware check did not complete successfully."""


def _manifest_version(manifest: object, device_class: int) -> int:
    """Select the firmware entry matching the configured GHL device class."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("GhlDevice"), list):
        raise GHLFirmwareError("Invalid GHL device firmware manifest")

    versions = set()
    for entry in manifest["GhlDevice"]:
        if not isinstance(entry, dict) or entry.get("DeviceClass") != device_class:
            continue
        version = entry.get("Version")
        if type(version) is not int or version <= 0:
            raise GHLFirmwareError("Invalid version for the GHL device class")
        versions.add(version)

    if len(versions) != 1:
        raise GHLFirmwareError("Missing or ambiguous GHL device firmware version")
    return versions.pop()


def _last_modified(value: str | None) -> datetime | None:
    """Read a valid timezone-aware HTTP Last-Modified timestamp."""
    if not value:
        return None
    try:
        date = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if date is None or date.tzinfo is None:
        return None
    return date.astimezone(timezone.utc)


async def _async_firmware_file(
    session: ClientSession,
    url: str,
    timeout: ClientTimeout,
) -> tuple[bool, datetime | None]:
    """Check file existence and last modification without fetching its body."""
    async with session.head(url, timeout=timeout) as response:
        if response.status == 404:
            return False, None
        if response.status != 200:
            raise GHLFirmwareError(
                f"Firmware file check returned HTTP {response.status}"
            )
        if response.headers.get("Content-Type", "").split(";")[0].strip().lower() == "text/html":
            raise GHLFirmwareError("Firmware file check returned an HTML page")
        return True, _last_modified(response.headers.get("Last-Modified"))


async def async_check_firmware(
    session: ClientSession,
    device_type: str,
) -> tuple[str, str | None]:
    """Return the newest eligible device version and its UTC file timestamp."""
    if device_type not in FIRMWARE_DEVICE_TYPES:
        raise GHLFirmwareError("Unsupported GHL firmware device type")

    device_class, directory, filename = FIRMWARE_DEVICE_TYPES[device_type]
    timeout = ClientTimeout(total=FIRMWARE_HTTP_TIMEOUT_SECONDS)

    def file_url(version: int) -> str:
        return FIRMWARE_DOWNLOAD_URL.format(
            directory=directory, filename=filename, version=version
        )

    try:
        async with session.get(
            FIRMWARE_MANIFEST_URL, timeout=timeout, headers={"Cache-Control": "no-cache"}
        ) as response:
            if response.status != 200:
                raise GHLFirmwareError(f"Firmware manifest returned HTTP {response.status}")
            manifest = await response.json()

        base_version = _manifest_version(manifest, device_class)
        newest_version = base_version
        newest_modified = None
        cutoff = datetime.now(timezone.utc) - timedelta(days=FIRMWARE_MIN_AGE_DAYS)

        # Check all candidates, including those after a missing version.
        for candidate in range(base_version + 1, base_version + FIRMWARE_VERSION_LOOKAHEAD + 1):
            exists, modified = await _async_firmware_file(
                session, file_url(candidate), timeout
            )
            if exists and modified is not None and modified <= cutoff:
                newest_version = candidate
                newest_modified = modified

        if newest_version == base_version:
            # The official manifest is authoritative even if the file or its
            # modification timestamp is not available.
            _, newest_modified = await _async_firmware_file(
                session, file_url(base_version), timeout
            )

    except (ClientError, TimeoutError, ValueError) as err:
        raise GHLFirmwareError(str(err)) from err

    version = f"{newest_version // 100}.{newest_version % 100:02d}"
    return version, newest_modified.isoformat() if newest_modified is not None else None
