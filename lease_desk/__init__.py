"""lease-desk: lease PDFs in, verified terms and cited answers out."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("lease-desk")
except PackageNotFoundError:  # running from a source tree without install
    __version__ = "0.0.0+unknown"
