"""Private, local-only exports. Never overwrite an existing file."""

import os
from pathlib import Path

from .errors import ConfigurationError


def save_private(path: Path, data: bytes) -> None:
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
        except OSError:
            path.unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ConfigurationError("Kunne ikke lagre. Velg en ny fil i en skrivbar mappe.") from exc
