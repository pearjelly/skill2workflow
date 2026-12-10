"""One self-filtered macOS filesystem stream. All callbacks complete before native release."""
import ctypes as c
from ctypes.util import find_library
import os


def _function(library, name, args, result):
    fn = getattr(library, name)
    fn.argtypes = args
    fn.restype = result
    return fn


class FileEvents:
    """FSEvents owns the callback queue. The Python callback must only signal its consumer."""

    def __init__(self, directory, wake):
        pointer = c.c_void_p
        flags_type = c.c_uint32
        cf, fs, dispatch = (c.CDLL(find_library(name)) for name in ("CoreFoundation", "FSEvents", "System"))
        callback_type = c.CFUNCTYPE(None, pointer, pointer, c.c_size_t, pointer,
                                    c.POINTER(flags_type), c.POINTER(c.c_uint64))

        @callback_type
        def delivered(stream, context, count, paths, flags, ids):
            # MustScanSubDirs, UserDropped, KernelDropped, EventIdsWrapped or RootChanged.
            wake(any(flags[i] & 0x2F for i in range(count)))

        self._callback = delivered
        self._context = (pointer * 5)()
        make_string = _function(cf, "CFStringCreateWithFileSystemRepresentation", [pointer, c.c_char_p], pointer)
        make_array = _function(cf, "CFArrayCreate", [pointer, c.POINTER(pointer), c.c_long, pointer], pointer)
        release = _function(cf, "CFRelease", [pointer], None)
        make_queue = _function(dispatch, "dispatch_queue_create", [c.c_char_p, pointer], pointer)
        self._release_queue = _function(dispatch, "dispatch_release", [pointer], None)
        self._barrier_type = c.CFUNCTYPE(None, pointer)
        self._drain = _function(dispatch, "dispatch_sync_f", [pointer, pointer, self._barrier_type], None)
        make_stream = _function(fs, "FSEventStreamCreate", [pointer, callback_type, pointer, pointer,
                                                           c.c_uint64, c.c_double, flags_type], pointer)
        set_queue = _function(fs, "FSEventStreamSetDispatchQueue", [pointer, pointer], None)
        start = _function(fs, "FSEventStreamStart", [pointer], c.c_ubyte)
        self._stop = _function(fs, "FSEventStreamStop", [pointer], None)
        self._invalidate = _function(fs, "FSEventStreamInvalidate", [pointer], None)
        self._release_stream = _function(fs, "FSEventStreamRelease", [pointer], None)
        self._stream = self._queue = None
        self._started = False
        path = make_string(None, os.fsencode(directory))
        if not path:
            raise OSError("cannot represent SQLite workspace path for FSEvents")
        try:
            paths = make_array(None, (pointer * 1)(path), 1, None)
            if not paths:
                raise OSError("cannot create FSEvents path list")
            try:
                # SinceNow, NoDefer, WatchRoot, IgnoreSelf, FileEvents.
                self._stream = make_stream(None, delivered, self._context, paths, 2**64 - 1, .05, 0x1E)
            finally:
                release(paths)
        finally:
            release(path)
        if not self._stream:
            raise OSError("cannot create SQLite workspace event stream")
        try:
            self._queue = make_queue(b"skill2workflow.sqlite-clock", None)
            if not self._queue:
                raise OSError("cannot create SQLite clock callback queue")
            set_queue(self._stream, self._queue)
            self._started = bool(start(self._stream))
            if not self._started:
                raise OSError("cannot start SQLite workspace event stream")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self._stream:
            if self._started:
                self._stop(self._stream)
            self._invalidate(self._stream)
            if self._queue:
                self._drain(self._queue, None, self._barrier_type(lambda _: None))
            self._release_stream(self._stream)
            self._stream = None
        if self._queue:
            self._release_queue(self._queue)
            self._queue = None
