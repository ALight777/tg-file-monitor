#!/usr/bin/env python3
"""Block application startup until a required CloudFS FUSE mount is visible.

The host path below a Docker bind mount can look like a normal, writable
directory when CloudDrive2 has not mounted it yet. Starting the downloader in
that state silently writes files to the host filesystem instead of uploading
them. This entrypoint checks the container's own mount namespace and only
executes the application after the expected FUSE mount is present.
"""

from __future__ import annotations

import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence


DEFAULT_TIMEOUT_SECONDS = 300.0
DEFAULT_POLL_SECONDS = 5.0
_MOUNTINFO_ESCAPE_RE = re.compile(r"\\([0-7]{3})")


@dataclass(frozen=True)
class MountEntry:
    mount_point: str
    fs_type: str
    source: str


def _decode_mountinfo_field(value: str) -> str:
    """Decode octal escapes used by /proc/*/mountinfo fields."""

    return _MOUNTINFO_ESCAPE_RE.sub(
        lambda match: chr(int(match.group(1), 8)),
        str(value or ""),
    )


def parse_mountinfo(text: str) -> Iterable[MountEntry]:
    for raw_line in str(text or "").splitlines():
        before, separator, after = raw_line.partition(" - ")
        if not separator:
            continue
        left_fields = before.split()
        right_fields = after.split()
        if len(left_fields) < 5 or len(right_fields) < 2:
            continue
        yield MountEntry(
            mount_point=_decode_mountinfo_field(left_fields[4]),
            fs_type=_decode_mountinfo_field(right_fields[0]),
            source=_decode_mountinfo_field(right_fields[1]),
        )


def cloudfs_mount_status(
    required_path: str,
    *,
    mountinfo_path: str = "/proc/self/mountinfo",
    expected_source: str = "CloudFS",
) -> tuple[bool, str]:
    target = os.path.normpath(os.path.abspath(required_path))
    try:
        with open(mountinfo_path, "r", encoding="utf-8") as handle:
            entries = list(parse_mountinfo(handle.read()))
    except OSError as exc:
        return False, f"cannot read {mountinfo_path}: {exc}"

    matching = [entry for entry in entries if os.path.normpath(entry.mount_point) == target]
    if not matching:
        return False, "path is not a separate mount in this container"

    source_name = str(expected_source or "").strip().casefold()
    for entry in matching:
        fs_type = entry.fs_type.casefold()
        source = entry.source.casefold()
        if not fs_type.startswith("fuse"):
            continue
        if source_name and source != source_name:
            continue
        return True, f"{entry.fs_type}/{entry.source}"

    observed = ", ".join(f"{entry.fs_type}/{entry.source}" for entry in matching)
    return False, f"unexpected mount type/source: {observed}"


def _env_seconds(name: str, default: float, *, minimum: float) -> float:
    raw = str(os.environ.get(name, "")).strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        print(
            f"[mount-guard] invalid {name}={raw!r}; using {default:g}",
            file=sys.stderr,
            flush=True,
        )
        return default
    return max(minimum, value)


def wait_for_cloudfs_mount(
    required_path: str,
    *,
    expected_source: str = "CloudFS",
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    mountinfo_path: str = "/proc/self/mountinfo",
) -> bool:
    started = time.monotonic()
    deadline = started + max(0.0, timeout_seconds)
    last_detail: Optional[str] = None

    while True:
        ready, detail = cloudfs_mount_status(
            required_path,
            mountinfo_path=mountinfo_path,
            expected_source=expected_source,
        )
        if ready:
            elapsed = time.monotonic() - started
            print(
                f"[mount-guard] ready: {required_path} is {detail} "
                f"(waited {elapsed:.1f}s)",
                flush=True,
            )
            return True

        now = time.monotonic()
        if now >= deadline:
            print(
                f"[mount-guard] timeout after {timeout_seconds:g}s: "
                f"{required_path}: {detail}; application will not start",
                file=sys.stderr,
                flush=True,
            )
            return False

        if detail != last_detail:
            print(
                f"[mount-guard] waiting for {required_path} "
                f"(expected fuse/{expected_source}): {detail}",
                file=sys.stderr,
                flush=True,
            )
            last_detail = detail
        time.sleep(min(max(0.1, poll_seconds), deadline - now))


def main(argv: Optional[Sequence[str]] = None) -> int:
    command = list(sys.argv[1:] if argv is None else argv)
    if not command:
        print("[mount-guard] no application command supplied", file=sys.stderr)
        return 64

    required_path = str(os.environ.get("CLOUDFS_REQUIRED_MOUNT", "")).strip()
    if required_path:
        if not os.path.isabs(required_path):
            print(
                f"[mount-guard] CLOUDFS_REQUIRED_MOUNT must be absolute: {required_path}",
                file=sys.stderr,
            )
            return 64
        expected_source = str(os.environ.get("CLOUDFS_MOUNT_SOURCE", "CloudFS")).strip()
        timeout_seconds = _env_seconds(
            "CLOUDFS_MOUNT_WAIT_TIMEOUT_SECONDS",
            DEFAULT_TIMEOUT_SECONDS,
            minimum=0.0,
        )
        poll_seconds = _env_seconds(
            "CLOUDFS_MOUNT_POLL_SECONDS",
            DEFAULT_POLL_SECONDS,
            minimum=0.1,
        )
        if not wait_for_cloudfs_mount(
            required_path,
            expected_source=expected_source,
            timeout_seconds=timeout_seconds,
            poll_seconds=poll_seconds,
        ):
            return 75

    os.execvp(command[0], command)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
