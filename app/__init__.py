"""AP_FileServer: self-hosted data server for ArduPilot vehicles."""
from importlib import metadata

try:
    __version__ = metadata.version("ap-fileserver")  # the one place the number is set: pyproject.toml
except metadata.PackageNotFoundError:
    __version__ = "0.0.1"
