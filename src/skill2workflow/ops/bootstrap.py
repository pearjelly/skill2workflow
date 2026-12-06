"""Publish initial workspace files under exclusive names and durable permissions."""
import os


def write_new_file(path, value, mode=0o600):
    data = value.encode("utf-8") if isinstance(value, str) else value
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(fd, mode)
            os.fsync(fd)
    finally:
        os.close(fd)
