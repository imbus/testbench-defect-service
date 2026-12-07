"""Replace a defect file with its staged successor without losing the file's permissions.

Every write goes to a staged file that then replaces the defect file in one step (see
`file_utils._replace_defect_file`). The staged file is a new file, created by the service
account with default permissions. Taking over the defect file's path with those permissions
would turn a workbook only the QA group may read into one everybody may read, and the testers
could no longer save it.

- Windows: `ReplaceFileW` swaps the files and gives the new one the ACL of the old one. Unlike
  `icacls /restore` it needs no privilege beyond being allowed to write the file.
- POSIX: the mode bits, and where the service may set them the owner and group, are copied to
  the staged file before it is moved into place.
"""

import contextlib
import os
import stat
import sys
from pathlib import Path

from testbench_defect_service.log import logger

#: Files a warning was already logged for. One warning per file and process is enough; a
#: sync writes the same file once per defect.
_warned: set[tuple[str, Path]] = set()

#: Windows errors that mean someone else has the file open, as Excel does while it shows the
#: workbook. The write is refused then, as `os.replace` would refuse it.
_FILE_IN_USE_ERRORS = frozenset({5, 32, 33})  # access denied, sharing and lock violation


def _warn_once(kind: str, path: Path, message: str, *args: object) -> None:
    if (kind, path) in _warned:
        return
    _warned.add((kind, path))
    logger.warning(message, *args)


def replace_keeping_security(staged: Path, target: Path) -> None:
    """Replace *target* with *staged* in one step, keeping the permissions of *target*.

    A failure to carry the permissions over is logged as a warning and the file is replaced
    all the same.

    Raises:
        OSError: When the file cannot be replaced, for example while it is open in Excel.
            *target* is unchanged then.
    """
    if not target.exists():
        staged.replace(target)
        return

    if target.stat().st_nlink > 1:
        _warn_once(
            "hardlink",
            target,
            "'%s' has other hard links; writing it replaces the file, so they keep the old content",
            target,
        )

    if sys.platform == "win32":
        error = _replace_file_windows(staged, target)
        if error == 0:
            return
        if error in _FILE_IN_USE_ERRORS:
            # With `winerror` set, Python derives errno and the subclass: PermissionError.
            raise OSError(None, ctypes.FormatError(error), str(target), error)
        _warn_once(
            "acl",
            target,
            "Could not keep the permissions of '%s' (ReplaceFileW error %s); it now has the "
            "default permissions of its folder",
            target,
            error,
        )
    else:
        _copy_posix_permissions(target, staged)
    staged.replace(target)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    #: Do not fail when the two files' attributes or streams cannot be merged.
    _REPLACEFILE_IGNORE_MERGE_ERRORS = 0x2

    def _replace_file_windows(staged: Path, target: Path) -> int:
        """Swap *target* for *staged* with `ReplaceFileW`; 0 or the Windows error code."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        replace_file = kernel32.ReplaceFileW
        replace_file.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.LPVOID,
        ]
        replace_file.restype = wintypes.BOOL
        if replace_file(
            str(target), str(staged), None, _REPLACEFILE_IGNORE_MERGE_ERRORS, None, None
        ):
            return 0
        return ctypes.get_last_error() or -1

else:

    def _copy_posix_permissions(target: Path, staged: Path) -> None:
        status = target.stat()
        try:
            staged.chmod(stat.S_IMODE(status.st_mode))
        except OSError as exc:
            _warn_once("mode", target, "Could not keep the mode of '%s': %s", target, exc)

        staged_status = staged.stat()
        if (staged_status.st_uid, staged_status.st_gid) == (status.st_uid, status.st_gid):
            return
        try:
            os.chown(staged, status.st_uid, status.st_gid)
        except OSError:
            # Only root may give a file away; keep at least the group where we belong to it.
            with contextlib.suppress(OSError):
                os.chown(staged, -1, status.st_gid)
            _warn_once(
                "owner",
                target,
                "'%s' now belongs to the service account; the service may not give it back "
                "to its owner (uid %s, gid %s)",
                target,
                status.st_uid,
                status.st_gid,
            )
