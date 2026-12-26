"""Windows."""

from __future__ import annotations

__lazy_modules__ = [
    "ntpath",
    "pathlib",
    "string",
    f"{__spec__.parent}._xdg",  # ty: ignore[missing-union-attribute]  # imported modules have a spec
]

import ntpath
import os
import string
import sys
from functools import cache
from pathlib import Path

from ._xdg import expand_user
from .api import PlatformDirsABC

TYPE_CHECKING = False
if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Final


class Windows(PlatformDirsABC):  # ruff:ignore[too-many-public-methods]  # full directory API
    """`MSDN on where to store app data files <https://learn.microsoft.com/en-us/windows/win32/shell/knownfolderid>`_.

    Makes use of the `appname <platformdirs.api.PlatformDirsABC.appname>`, `appauthor
    <platformdirs.api.PlatformDirsABC.appauthor>`, `version <platformdirs.api.PlatformDirsABC.version>`, `roaming
    <platformdirs.api.PlatformDirsABC.roaming>`, `opinion <platformdirs.api.PlatformDirsABC.opinion>`, `ensure_exists
    <platformdirs.api.PlatformDirsABC.ensure_exists>`.

    """

    @property
    def site_config_dir(self) -> str:
        """Config directory shared by users, same as `site_data_dir`."""
        return self.site_data_dir

    @property
    def site_data_dir(self) -> str:
        r"""Data directory shared by users, e.g. ``C:\ProgramData\$appauthor\$appname``."""
        return self._append_parts(os.path.normpath(get_win_folder("CSIDL_COMMON_APPDATA")))

    def _append_parts(self, path: str, *, opinion_value: str | None = None) -> str:
        params = []
        if self.appname:
            if self.appauthor is not False:
                params.append(self.appauthor or self.appname)
            params.append(self.appname)
            if opinion_value is not None and self.opinion:
                params.append(opinion_value)
            if self.version:
                params.append(self.version)
        path = os.path.join(path, *params)  # ruff:ignore[os-path-join]  # preserve path separators
        self._optionally_create_directory(path, private=False)
        return path

    @property
    def user_cache_dir(self) -> str:
        r"""Cache directory tied to the user (if opinionated with ``Cache`` folder within ``$appname``) e.g. ``%USERPROFILE%\AppData\Local\$appauthor\$appname\Cache\$version``."""
        return self._append_parts(os.path.normpath(get_win_folder("CSIDL_LOCAL_APPDATA")), opinion_value="Cache")

    @property
    def site_cache_dir(self) -> str:
        r"""Cache directory shared by users, e.g. ``C:\ProgramData\$appauthor\$appname\Cache\$version``."""
        return self._append_parts(os.path.normpath(get_win_folder("CSIDL_COMMON_APPDATA")), opinion_value="Cache")

    @property
    def user_state_dir(self) -> str:
        """State directory tied to the user, same as `user_data_dir`."""
        return self.user_data_dir

    @property
    def user_data_dir(self) -> str:
        r"""Data directory tied to the user, e.g. ``%USERPROFILE%\AppData\Local\$appauthor\$appname`` (not roaming) or ``%USERPROFILE%\AppData\Roaming\$appauthor\$appname`` (roaming)."""
        path = os.path.normpath(get_win_folder("CSIDL_APPDATA" if self.roaming else "CSIDL_LOCAL_APPDATA"))
        return self._append_parts(path)

    @property
    def site_state_dir(self) -> str:
        """State directory shared by users, same as `site_data_dir`."""
        return self.site_data_dir

    @property
    def user_log_dir(self) -> str:
        """Log directory tied to the user, same as `user_data_dir` if not opinionated else ``Logs`` in it."""
        path = self.user_data_dir
        if self.opinion:
            path = os.path.join(path, "Logs")  # ruff:ignore[os-path-join]  # preserve path separators
            self._optionally_create_directory(path, private=False)
        return path

    @property
    def site_log_dir(self) -> str:
        """Log directory shared by users, same as `site_data_dir` if not opinionated else ``Logs`` in it."""
        path = self.site_data_dir
        if self.opinion:
            path = os.path.join(path, "Logs")  # ruff:ignore[os-path-join]  # preserve path separators
            self._optionally_create_directory(path, private=False)
        return path

    @property
    def user_documents_dir(self) -> str:
        r"""Documents directory tied to the user e.g. ``%USERPROFILE%\Documents``."""
        return os.path.normpath(get_win_folder("CSIDL_PERSONAL"))

    @property
    def user_downloads_dir(self) -> str:
        r"""Downloads directory tied to the user e.g. ``%USERPROFILE%\Downloads``."""
        return os.path.normpath(get_win_folder("CSIDL_DOWNLOADS"))

    @property
    def user_pictures_dir(self) -> str:
        r"""Pictures directory tied to the user e.g. ``%USERPROFILE%\Pictures``."""
        return os.path.normpath(get_win_folder("CSIDL_MYPICTURES"))

    @property
    def user_videos_dir(self) -> str:
        r"""Videos directory tied to the user e.g. ``%USERPROFILE%\Videos``."""
        return os.path.normpath(get_win_folder("CSIDL_MYVIDEO"))

    @property
    def user_music_dir(self) -> str:
        r"""Music directory tied to the user e.g. ``%USERPROFILE%\Music``."""
        return os.path.normpath(get_win_folder("CSIDL_MYMUSIC"))

    @property
    def user_desktop_dir(self) -> str:
        r"""Desktop directory tied to the user, e.g. ``%USERPROFILE%\Desktop``."""
        return os.path.normpath(get_win_folder("CSIDL_DESKTOPDIRECTORY"))

    @property
    def user_projects_dir(self) -> str:
        r"""Projects directory tied to the user, e.g. ``%USERPROFILE%\Projects``."""
        return os.path.normpath(expand_user("~/Projects"))

    @property
    def user_publicshare_dir(self) -> str:
        r"""Public share directory e.g. ``C:\Users\Public``."""
        return os.path.normpath(get_win_folder("CSIDL_PUBLIC"))

    @property
    def user_templates_dir(self) -> str:
        r"""Templates directory tied to the user e.g. ``%APPDATA%\Microsoft\Windows\Templates``."""
        return os.path.normpath(get_win_folder("CSIDL_TEMPLATES"))

    @property
    def user_fonts_dir(self) -> str:
        r"""Fonts directory tied to the user e.g. ``%LOCALAPPDATA%\Microsoft\Windows\Fonts``."""
        return os.path.normpath(str(Path(get_win_folder("CSIDL_LOCAL_APPDATA")) / "Microsoft" / "Windows" / "Fonts"))

    @property
    def user_preference_dir(self) -> str:
        r"""Preference directory tied to the user, same as ``user_config_dir``."""
        return self.user_config_dir

    @property
    def user_config_dir(self) -> str:
        """Config directory tied to the user, same as `user_data_dir`."""
        return self.user_data_dir

    @property
    def user_bin_dir(self) -> str:
        r"""Bin directory tied to the user, e.g. ``%LOCALAPPDATA%\Programs``."""
        return os.path.normpath(get_win_folder("CSIDL_USER_PROGRAM_FILES"))

    @property
    def site_bin_dir(self) -> str:
        r"""Bin directory shared by users, e.g. ``C:\ProgramData\bin``."""
        # preserve path separators
        return os.path.normpath(os.path.join(get_win_folder("CSIDL_COMMON_APPDATA"), "bin"))  # ruff:ignore[os-path-join]

    @property
    def user_applications_dir(self) -> str:
        r"""Applications directory tied to the user, e.g. ``Start Menu\Programs``."""
        return os.path.normpath(get_win_folder("CSIDL_PROGRAMS"))

    @property
    def site_applications_dir(self) -> str:
        r"""Applications directory shared by users, e.g. ``C:\ProgramData\Microsoft\Windows\Start Menu\Programs``."""
        return os.path.normpath(get_win_folder("CSIDL_COMMON_PROGRAMS"))

    @property
    def site_runtime_dir(self) -> str:
        """Runtime directory shared by users, same as `user_runtime_dir`."""
        return self.user_runtime_dir

    @property
    def user_runtime_dir(self) -> str:
        r"""Runtime directory tied to the user, e.g. ``%USERPROFILE%\AppData\Local\Temp\$appauthor\$appname``."""
        # preserve path separators
        path = os.path.normpath(os.path.join(get_win_folder("CSIDL_LOCAL_APPDATA"), "Temp"))  # ruff:ignore[os-path-join]
        return self._append_parts(path)


def get_win_folder(csidl_name: str) -> str:
    """Return the folder for a ``CSIDL_*`` name, preferring the ``WIN_PD_OVERRIDE_<name>`` environment variable.

    :param csidl_name: the ``CSIDL_*`` name, such as ``CSIDL_APPDATA``.

    :returns: the folder path.

    """  # simplint: ignore[function-docstring]  # retain existing docstring
    env_var = f"WIN_PD_OVERRIDE_{csidl_name.removeprefix('CSIDL_')}"
    if _is_fully_qualified(override := os.environ.get(env_var, "").lstrip().rstrip(string.whitespace)):
        return override
    return _RESOLVE_WIN_FOLDER(csidl_name)


def _is_fully_qualified(path: str) -> bool:
    norm = ntpath.normpath(path)
    # splitdrive stops at \\?\UNC without a server and always at \\.\UNC, whose prefix would read as server "?" or ".".
    if norm[:7].upper() in {"\\\\?\\UNC", "\\\\.\\UNC"} and norm[7:8] in {"", "\\"}:
        return _names_share(norm[8:])
    drive, tail = ntpath.splitdrive(norm)
    if drive[:4] in {"\\\\?\\", "\\\\.\\"}:
        # A device drive letter needs its root; another device namespace, such as Volume{GUID}, needs a name.
        return tail.startswith("\\") if drive[5:6] == ":" else bool(drive[4:])
    if not drive.startswith("\\"):
        return bool(drive) and tail.startswith("\\")
    return _names_share(drive[2:])


def _names_share(unc: str) -> bool:
    # Windows drops a "." or ".." server or share while resolving, which would make the app name the share.
    server, _, rest = unc.partition("\\")
    return all(part not in {"", ".", ".."} for part in (server, rest.partition("\\")[0]))


def get_win_folder_from_env_vars(csidl_name: str) -> str:
    """Return the folder named by its environment variable, such as ``APPDATA`` for ``CSIDL_APPDATA``.

    :param csidl_name: the ``CSIDL_*`` name, such as ``CSIDL_APPDATA``.

    :returns: the folder path.
    :raises ValueError: when the name has no environment variable or the variable is unset.

    """  # simplint: ignore[function-docstring]  # retain existing docstring
    result = get_win_folder_if_csidl_name_not_env_var(csidl_name)
    if result is not None:
        return result

    env_var_name = {
        "CSIDL_APPDATA": "APPDATA",
        "CSIDL_COMMON_APPDATA": "ALLUSERSPROFILE",
        "CSIDL_LOCAL_APPDATA": "LOCALAPPDATA",
    }.get(csidl_name)
    if env_var_name is None:
        msg = f"Unknown CSIDL name: {csidl_name}"
        raise ValueError(msg)
    if not (result := os.environ.get(env_var_name)):
        msg = f"Unset environment variable: {env_var_name}"
        raise ValueError(msg)
    return result


def get_win_folder_if_csidl_name_not_env_var(csidl_name: str) -> str | None:
    """Return the folder for a name the shell resolves itself, or ``None`` for every other name.

    :param csidl_name: the ``CSIDL_*`` name, such as ``CSIDL_PERSONAL``.

    :returns: the folder path, or ``None``.
    :raises KeyError: when the environment variable the folder is based on is unset.

    """  # simplint: ignore[function-docstring]  # retain existing docstring
    if (
        env_var_and_parts := {
            "CSIDL_PERSONAL": ("USERPROFILE", "Documents"),
            "CSIDL_DOWNLOADS": ("USERPROFILE", "Downloads"),
            "CSIDL_MYPICTURES": ("USERPROFILE", "Pictures"),
            "CSIDL_MYVIDEO": ("USERPROFILE", "Videos"),
            "CSIDL_MYMUSIC": ("USERPROFILE", "Music"),
            "CSIDL_DESKTOPDIRECTORY": ("USERPROFILE", "Desktop"),
            "CSIDL_PROGRAMS": ("APPDATA", "Microsoft", "Windows", "Start Menu", "Programs"),
            "CSIDL_TEMPLATES": ("APPDATA", "Microsoft", "Windows", "Templates"),
            "CSIDL_USER_PROGRAM_FILES": ("LOCALAPPDATA", "Programs"),
        }.get(csidl_name)
    ) is not None:
        env_var, *parts = env_var_and_parts
        if not (value := os.environ.get(env_var)):
            raise KeyError(env_var)  # same error os.environ[env_var] gives for an unset variable
        return os.path.join(os.path.normpath(value), *parts)  # ruff:ignore[os-path-join]  # preserve path separators

    if csidl_name == "CSIDL_PUBLIC":
        # a machine-wide folder, so the user's home says nothing about where it is
        if public := _fully_qualified_env("PUBLIC"):
            return public
        system_drive = os.environ.get("SYSTEMDRIVE", "")
        drive = system_drive if system_drive[1:] == ":" and system_drive[0] in string.ascii_letters else "C:"
        return str(Path(f"{drive}\\", "Users", "Public"))

    if csidl_name == "CSIDL_COMMON_PROGRAMS":
        base = _fully_qualified_env("PROGRAMDATA") or _fully_qualified_env("ALLUSERSPROFILE") or "C:\\ProgramData"
        return str(Path(os.path.normpath(base), "Microsoft", "Windows", "Start Menu", "Programs"))
    return None


def _fully_qualified_env(name: str) -> str | None:
    value = os.environ.get(name, "")
    # Normalization can turn .\D:\Users into D:\Users.
    return value if ntpath.isabs(value) and _is_fully_qualified(value) else None


# The registry is a fallback at best, it does not guarantee the right answer for every CSIDL_* name.
def get_win_folder_from_registry(csidl_name: str) -> str:
    """Return the folder recorded in the Shell Folders registry key, which may differ from the shell for some names.

    :param csidl_name: the ``CSIDL_*`` name, such as ``CSIDL_APPDATA``.

    :returns: the folder path.

    """  # simplint: ignore[function-docstring]  # retain existing docstring
    machine_names = {
        "CSIDL_COMMON_APPDATA",
        "CSIDL_COMMON_PROGRAMS",
    }
    shell_folder_name = {
        "CSIDL_APPDATA": "AppData",
        "CSIDL_COMMON_APPDATA": "Common AppData",
        "CSIDL_LOCAL_APPDATA": "Local AppData",
        "CSIDL_PERSONAL": "Personal",
        "CSIDL_DOWNLOADS": "{374DE290-123F-4565-9164-39C4925E467B}",
        "CSIDL_MYPICTURES": "My Pictures",
        "CSIDL_MYVIDEO": "My Video",
        "CSIDL_MYMUSIC": "My Music",
        "CSIDL_DESKTOPDIRECTORY": "Desktop",
        "CSIDL_PROGRAMS": "Programs",
        "CSIDL_COMMON_PROGRAMS": "Common Programs",
        "CSIDL_TEMPLATES": "Templates",
    }.get(csidl_name)
    if shell_folder_name is None:
        return get_win_folder_from_env_vars(csidl_name)
    if sys.platform != "win32":  # only needed for mypy type checker to know that this code runs only on Windows
        raise NotImplementedError
    import winreg  # ruff:ignore[import-outside-top-level]  # Windows-only dependency

    # Use HKEY_LOCAL_MACHINE for system-wide folders, HKEY_CURRENT_USER for user-specific folders
    hkey = winreg.HKEY_LOCAL_MACHINE if csidl_name in machine_names else winreg.HKEY_CURRENT_USER

    with winreg.OpenKey(hkey, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as key:
        directory, _ = winreg.QueryValueEx(key, shell_folder_name)
    return str(directory)


@cache
def _build_get_win_folder_via_ctypes() -> Callable[[str], str]:
    # Build the resolver once; a fresh ``_GUID`` per call leaks ctypes pointer types.
    #
    # See https://github.com/tox-dev/platformdirs/issues/501.
    if sys.platform != "win32":  # only needed for type checker to know that this code runs only on Windows
        raise NotImplementedError
    from ctypes import (  # ruff:ignore[import-outside-top-level]  # Windows-only dependency
        HRESULT,
        POINTER,
        Structure,
        WinDLL,
        byref,
        wintypes,
    )

    class _GUID(Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", wintypes.BYTE * 8),
        ]

    ole32 = WinDLL("ole32")
    ole32.CLSIDFromString.restype = HRESULT
    ole32.CLSIDFromString.argtypes = [wintypes.LPCOLESTR, POINTER(_GUID)]
    ole32.CoTaskMemFree.restype = None
    ole32.CoTaskMemFree.argtypes = [wintypes.LPVOID]

    shell32 = WinDLL("shell32")
    shell32.SHGetKnownFolderPath.restype = HRESULT
    shell32.SHGetKnownFolderPath.argtypes = [POINTER(_GUID), wintypes.DWORD, wintypes.HANDLE, POINTER(wintypes.LPWSTR)]

    known_folder_guids: dict[str, str] = {
        "CSIDL_APPDATA": "{3EB685DB-65F9-4CF6-A03A-E3EF65729F3D}",
        "CSIDL_COMMON_APPDATA": "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}",
        "CSIDL_LOCAL_APPDATA": "{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}",
        "CSIDL_PERSONAL": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
        "CSIDL_MYPICTURES": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
        "CSIDL_MYVIDEO": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
        "CSIDL_MYMUSIC": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
        "CSIDL_DOWNLOADS": "{374DE290-123F-4565-9164-39C4925E467B}",
        "CSIDL_DESKTOPDIRECTORY": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
        "CSIDL_PROGRAMS": "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}",
        "CSIDL_COMMON_PROGRAMS": "{0139D44E-6AFE-49F2-8690-3DAFCAE6FFB8}",
        "CSIDL_TEMPLATES": "{A63293E8-664E-48DB-A079-DF759E0509F7}",
        "CSIDL_PUBLIC": "{DFDF76A2-C82A-4D63-906A-5644AC457385}",
        "CSIDL_USER_PROGRAM_FILES": "{5CD7AEE2-2219-4A67-B85D-6C9CE15660CB}",
    }

    # Not exposed by CPython; defined in the Windows SDK (shlobj_core.h)
    kf_flag_dont_verify: int = 0x00004000

    def resolve(csidl_name: str) -> str:
        folder_guid = known_folder_guids.get(csidl_name)
        if folder_guid is None:
            msg = f"Unknown CSIDL name: {csidl_name}"
            raise ValueError(msg)

        guid = _GUID()
        ole32.CLSIDFromString(folder_guid, byref(guid))

        path_ptr = wintypes.LPWSTR()
        try:
            shell32.SHGetKnownFolderPath(byref(guid), kf_flag_dont_verify, None, byref(path_ptr))
            result = path_ptr.value
        finally:
            ole32.CoTaskMemFree(path_ptr)

        if result is None:
            msg = f"SHGetKnownFolderPath returned NULL for {csidl_name}"
            raise ValueError(msg)

        return result

    return resolve


def get_win_folder_via_ctypes(csidl_name: str) -> str:
    """Return the folder from the Windows shell API, called through ``ctypes``.

    :param csidl_name: the ``CSIDL_*`` name, such as ``CSIDL_APPDATA``.

    :returns: the folder path.

    """  # simplint: ignore[function-docstring]  # retain existing docstring
    return _build_get_win_folder_via_ctypes()(csidl_name)


def _pick_get_win_folder() -> Callable[[str], str]:
    # Select the best method to resolve Windows folder paths: ctypes, then registry, then environment variables.
    try:
        import ctypes  # ruff:ignore[import-outside-top-level, unused-import]  # Windows-only dependency
    except ImportError:
        pass
    else:
        return get_win_folder_via_ctypes
    try:
        import winreg  # ruff:ignore[import-outside-top-level, unused-import]  # Windows-only dependency
    except ImportError:
        return get_win_folder_from_env_vars
    else:
        return get_win_folder_from_registry


_RESOLVE_WIN_FOLDER: Final[Callable[[str], str]] = _pick_get_win_folder()


__all__ = [
    "Windows",
]
