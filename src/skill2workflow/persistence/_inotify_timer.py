"""Post-transaction timer hints for local ext4 workspaces on Linux."""
import asyncio
import errno
import os
import stat
import struct

from ..state_layout import UNIFIED_DATABASE

_NAME = ".skill2workflow-timer-notice"
_PATH = getattr(os, "O_PATH", None)
_CLOSE_READ = 0x10
_ATTRIB = 0x4
_SELF = 0x400 | 0x800  # DELETE_SELF | MOVE_SELF
_LOST = _ATTRIB | _SELF | 0x2000 | 0x4000 | 0x8000  # UNMOUNT, Q_OVERFLOW, IGNORED
_EVENT = struct.Struct("iIII")


def _local_ext4(directory_fd):
    # Use the pinned directory's mount, including bind mounts in containers.
    with open(f"/proc/self/fdinfo/{directory_fd}", encoding="ascii") as fields:
        mount = next((line.split()[1] for line in fields if line.startswith("mnt_id:")), None)
    if mount is None:
        return False
    wanted = mount.encode()
    with open("/proc/self/mountinfo", "rb") as mounts:
        for line in mounts:
            if line.split(b" ", 1)[0] == wanted:
                return line.partition(b" - ")[2].split(b" ", 1)[0] == b"ext4"
    return False


def _pin_marker(path, *, directory_fd=None):
    # O_PATH inspects an existing inode without opening a FIFO or device.
    if _PATH is None:
        raise OSError(errno.ENOTSUP, "inode pinning unavailable")
    fd = os.open(path, _PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory_fd)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or
                info.st_nlink != 1 or info.st_size or stat.S_IMODE(info.st_mode) != 0o600):
            raise OSError(errno.EINVAL, "unrecognized timer notification file")
        return fd
    except BaseException:
        os.close(fd)
        raise


def pulse(database):
    """A read-only close signals every service watching this inode after transaction exit."""
    if database.name != UNIFIED_DATABASE:
        return
    try:
        fd = _pin_marker(database.parent / _NAME)
        try:
            os.close(os.open(f"/proc/self/fd/{fd}", os.O_RDONLY | os.O_CLOEXEC))
        finally:
            os.close(fd)
    except OSError:
        pass  # The existing lease renewal reconciles a missed hint.


class FileEvents:
    def __init__(self, directory, wake):
        self.loop = asyncio.get_running_loop()
        self.wake = wake
        self.fd = -1
        self.registered = False
        import ctypes
        oslib = ctypes.CDLL(None, use_errno=True)
        init = oslib.inotify_init1
        init.argtypes, init.restype = [ctypes.c_int], ctypes.c_int
        add = oslib.inotify_add_watch
        add.argtypes, add.restype = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32], ctypes.c_int

        def watch(target, mask):
            wd = add(self.fd, os.fsencode(f"/proc/self/fd/{target}"), mask)
            if wd < 0:
                raise OSError(ctypes.get_errno(), "timer notification watch unavailable")
            return wd

        if _PATH is None:
            raise OSError(errno.ENOTSUP, "inode pinning unavailable")
        root = os.open(directory, _PATH | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            if not _local_ext4(root):
                raise OSError(errno.ENOTSUP, "timer notification mount unavailable")
            self.fd = init(os.O_NONBLOCK | os.O_CLOEXEC)
            if self.fd < 0:
                raise OSError(ctypes.get_errno(), "inotify unavailable")
            watch(root, _SELF)
            try:
                os.close(os.open(_NAME, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC,
                                 0o600, dir_fd=root))
            except FileExistsError:
                pass
            marker = _pin_marker(_NAME, directory_fd=root)
            try:
                self.notice = watch(marker, _CLOSE_READ | _ATTRIB | _SELF)
                if (not os.path.samestat(os.fstat(marker), os.stat(_NAME, dir_fd=root, follow_symlinks=False))
                        or not os.path.samestat(os.fstat(root), directory.stat())):
                    raise OSError(errno.ESTALE, "timer notification path changed")
            finally:
                os.close(marker)
            self.loop.add_reader(self.fd, self._read)
            self.registered = True
        except BaseException:
            self.close()
            raise
        finally:
            os.close(root)

    def _read(self):
        try:
            batch = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            batch = b""
        # Both watches observe only their own inode. No names appear in the records.
        if not batch or len(batch) % _EVENT.size:
            invalid, pulse_seen = True, False
        else:
            invalid = pulse_seen = False
            for wd, mask, _, size in _EVENT.iter_unpack(batch):
                invalid |= bool(mask & _LOST) or size != 0
                pulse_seen |= wd == self.notice and bool(mask & _CLOSE_READ)
        if invalid:
            self.close()
        if invalid or pulse_seen:
            self.wake(invalid)

    def close(self):
        if self.registered:
            if not self.loop.is_closed():
                self.loop.remove_reader(self.fd)
            self.registered = False
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
