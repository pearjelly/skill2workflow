"""Private failure and progress recorder for the optional baseline unit check."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from time import monotonic_ns


ROOT = Path(__file__).resolve().parents[1]
DIAGNOSTIC_SCHEMA_VERSION = 'skill2workflow-unit-test-diagnostics-0.1.0'
MAX_FAILURE_LOG_BYTES = 1024 * 1024


def retain_quickstart_package_diagnostics(source_dir: Path) -> Path:
    """Keep only bounded private child logs before a test workspace is removed."""
    captured = {}
    for name, limit in (('summary.json', 8192), ('stderr.log', 1024 * 1024)):
        source = Path(source_dir) / name
        before = source.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError('package diagnostic source is invalid')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(str(source), flags), 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if (not stat.S_ISREG(opened.st_mode)
                    or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                    or opened.st_size > limit):
                raise ValueError('package diagnostic source is invalid')
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError('package diagnostic source exceeds its limit')
        captured[name] = data
    target = Path(tempfile.mkdtemp(prefix='skill2workflow-package-failure-'))
    try:
        target.chmod(0o700)
        for name, data in captured.items():
            with os.fdopen(_private_descriptor(target / name), 'wb') as stream:
                stream.write(data)
    except BaseException:
        shutil.rmtree(target)
        raise
    return target


def _private_descriptor(path: Path) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(str(path), flags, 0o600)
    try:
        os.set_inheritable(descriptor, False)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


class _FailureLog:
    def __init__(self, path: Path):
        self.descriptor = _private_descriptor(path)
        self.bytes_written = 0
        self.truncated = False
        self.capture_error = False

    def record(self, kind, test, detail=''):
        if self.truncated or self.capture_error:
            return
        try:
            data = (kind + ' ' + test.id() + '\n' + detail + '\n').encode('utf-8', 'backslashreplace')
            remaining = MAX_FAILURE_LOG_BYTES - self.bytes_written
            if len(data) > remaining:
                self.truncated = True
                data = data[:remaining].decode('utf-8', 'ignore').encode('utf-8')
            while data:
                written = os.write(self.descriptor, data)
                if written <= 0:
                    raise OSError('diagnostic write made no progress')
                self.bytes_written += written
                data = data[written:]
        except Exception:
            self.capture_error = True

    def close(self):
        try:
            os.close(self.descriptor)
        except OSError:
            self.capture_error = True


def _discover_tests():
    return unittest.TestLoader().discover('tests')


def _case_label(test):
    # Don't call custom id()/repr() methods: they can include fixture values.
    parts = (type(test).__module__, type(test).__name__, getattr(test, '_testMethodName', None))
    if any(not isinstance(p, str) or len(p) > 256 for p in parts):
        return 'unidentified'
    label = '.'.join(parts)
    if len(label) <= 256 and label.isascii() and all(p.isidentifier() for p in label.split('.')):
        return label
    return 'unidentified'


class _Progress:
    def __init__(self, root):
        self.path = root / 'progress.json'
        self.origin = monotonic_ns()
        self.started = self.finished = 0
        self.case = None
        self.slowest = []
        self.capture_error = False
        self.publish('discovering')

    def start(self, test):
        self.started += 1
        self.case = _case_label(test)
        self.start_time = monotonic_ns()
        self.publish('in_test')

    def stop(self):
        duration = (monotonic_ns() - self.start_time) // 1_000_000
        self.finished += 1
        self.slowest = sorted([*self.slowest, (duration, self.case)], reverse=True)[:3]
        self.publish('between_tests')

    def publish(self, phase):
        if self.capture_error:
            return
        snapshot = dict(phase=phase, case=self.case, started=self.started, finished=self.finished,
                        elapsed_ms=(monotonic_ns() - self.origin) // 1_000_000,
                        slowest_finished=[dict(case=name, duration_ms=ms) for ms, name in self.slowest])
        staging = self.path.with_suffix('.tmp')
        try:
            fd = _private_descriptor(staging)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                    json.dump(snapshot, stream, sort_keys=True)
                    stream.write('\n')
                os.replace(staging, self.path)
            except BaseException:
                staging.unlink(missing_ok=True)
                raise
        except OSError:
            self.capture_error = True


def run_suite(output_dir: Path, *, suite=None):
    """Run ordinary discovery, retaining bounded progress and failure details."""
    root = Path(output_dir)
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError('diagnostic output directory must be new') from None
    root.chmod(0o700)
    log = _FailureLog(root / 'failures.log')
    progress = _Progress(root)

    class Result(unittest.TextTestResult):
        def startTest(self, test):
            super().startTest(test)
            progress.start(test)

        def stopTest(self, test):
            super().stopTest(test)
            progress.stop()

        def addFailure(self, test, error):
            super().addFailure(test, error)
            log.record('FAIL', test, self.failures[-1][1])

        def addError(self, test, error):
            super().addError(test, error)
            log.record('ERROR', test, self.errors[-1][1])

        def addSubTest(self, test, subtest, error):
            super().addSubTest(test, subtest, error)
            if error is not None:
                collection = self.failures if issubclass(error[0], test.failureException) else self.errors
                log.record('SUBTEST', subtest, collection[-1][1])

        def addUnexpectedSuccess(self, test):
            super().addUnexpectedSuccess(test)
            log.record('UNEXPECTED_SUCCESS', test)

    try:
        if suite is None:
            suite = _discover_tests()
        # Keep ordinary testcase stdout/stderr untouched. The baseline parent
        # still suppresses both; only this result reporter uses a quiet stream.
        with open(os.devnull, 'w', encoding='utf-8') as quiet:
            result = unittest.TextTestRunner(
                stream=quiet, verbosity=2, resultclass=Result,
                warnings=None if sys.warnoptions else 'default',
            ).run(suite)
    finally:
        log.close()
    capture_error = log.capture_error or progress.capture_error
    report = {
        'schema_version': DIAGNOSTIC_SCHEMA_VERSION,
        'status': 'passed' if result.wasSuccessful() and not capture_error else 'failed',
        'tests_successful': result.wasSuccessful(),
        'tests_run': result.testsRun,
        'failures': len(result.failures),
        'errors': len(result.errors),
        'skipped': len(result.skipped),
        'expected_failures': len(result.expectedFailures),
        'unexpected_successes': len(result.unexpectedSuccesses),
        'failure_log_bytes': log.bytes_written,
        'truncated': log.truncated,
        'capture_error': capture_error,
    }
    descriptor = _private_descriptor(root / 'summary.json')
    with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write('\n')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = run_suite(args.output_dir)
    except (OSError, ValueError, RuntimeError, ImportError):
        print('unit test diagnostics could not be completed', file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    # Match `python -m unittest` import resolution from the checkout root,
    # rather than adding scripts/ as another source of top-level modules.
    sys.path[0] = str(ROOT)
    raise SystemExit(main())
