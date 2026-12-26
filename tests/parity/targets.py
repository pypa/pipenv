"""Sample marker truth on the host and a fixed CPython CI matrix."""

from pipenv.patched.pip._vendor.packaging.markers import default_environment
from tests.parity.contract import Target

_PLATFORMS = (
    ("linux", "Linux", "posix", "x86_64", "6.8.0"),
    ("darwin", "Darwin", "posix", "arm64", "24.0.0"),
    ("win32", "Windows", "nt", "AMD64", "10"),
)

HOST = Target("host", default_environment())
TARGETS = (HOST,) + tuple(
    Target(
        f"{platform}-3.{minor}",
        {
            "implementation_name": "cpython",
            "implementation_version": f"3.{minor}.0",
            "os_name": os_name,
            "platform_machine": machine,
            "platform_python_implementation": "CPython",
            "platform_release": release,
            "platform_system": system,
            "platform_version": release,
            "python_full_version": f"3.{minor}.0",
            "python_version": f"3.{minor}",
            "sys_platform": platform,
        },
    )
    for platform, system, os_name, machine, release in _PLATFORMS
    for minor in range(11, 16)
)
