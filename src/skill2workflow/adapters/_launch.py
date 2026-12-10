"""Install per-process limits before replacing this child with the requested program."""
import os
import resource
import sys


def cap(which, maximum):
    _, hard = resource.getrlimit(which)
    limit = maximum if hard == resource.RLIM_INFINITY else min(maximum, hard)
    resource.setrlimit(which, (limit, limit))


if __name__ == "__main__":
    cap(resource.RLIMIT_CORE, 0)
    cap(resource.RLIMIT_CPU, int(sys.argv[1]))
    cap(resource.RLIMIT_NOFILE, 128)
    cap(resource.RLIMIT_FSIZE, 16 * 1024 * 1024)
    if sys.platform.startswith("linux"):
        cap(resource.RLIMIT_AS, 768 * 1024 * 1024)
    os.umask(0o077)
    os.execvp(sys.argv[2], sys.argv[2:])
