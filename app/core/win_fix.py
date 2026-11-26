"""Windows environment compatibility fix for pywin32 and native DLL loading."""

import os
import sys
from pathlib import Path


def setup_windows_dll_paths() -> None:
    """Ensure pywin32 DLLs and site-packages paths are registered on Windows."""
    if sys.platform != "win32":
        return

    # Check potential site-packages locations (virtualenv priority)
    candidate_locations = [
        Path(__file__).resolve().parent.parent.parent / ".venv" / "Lib" / "site-packages",
        Path(sys.prefix) / "Lib" / "site-packages",
    ]

    for site_packages in candidate_locations:
        if site_packages.exists():
            pywin32_system32 = site_packages / "pywin32_system32"
            win32_dir = site_packages / "win32"
            win32_lib = site_packages / "win32" / "lib"

            if pywin32_system32.exists():
                try:
                    os.add_dll_directory(str(pywin32_system32))
                except (AttributeError, OSError):
                    pass

            for p in (win32_dir, win32_lib, site_packages):
                p_str = str(p)
                if p.exists() and p_str not in sys.path:
                    sys.path.insert(0, p_str)


# Execute setup upon module import
setup_windows_dll_paths()

try:
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass
