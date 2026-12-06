"""Private descriptors and exact byte accounting for diagnostic captures."""

import os


def open_private_capture(path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(path), flags, 0o600)
    try:
        os.set_inheritable(descriptor, False)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


class CaptureBytes:
    def __init__(self, descriptor):
        self.descriptor = descriptor
        self.bytes_written = 0

    def write(self, data):
        while data:
            written = os.write(self.descriptor, data)
            if written <= 0:
                raise OSError("diagnostic write made no progress")
            self.bytes_written += written
            data = data[written:]
