# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
#
# Background work of the plugin: the only place that creates threads.
#
#   - two shared pools, sized from the CPUs and the free memory of this machine: 'rede'
#     (HTTP requests) and 'gdal' (remote images and rasters). Every feature uses them, so two
#     queries at the same time never add up their threads;
#   - worker threads never touch Qt: results are collected by a timer on the main thread;
#   - no QApplication.processEvents(): the interface stays free while a Job runs, and a new
#     query cancels the previous one instead of running inside it;
#   - run_wait() is for the steps that must finish before the next one (opening a package):
#     the window keeps repainting, but clicks and keys are held until it ends.

import os
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor, CancelledError

from qgis.PyQt.QtCore import QEventLoop, QObject, QTimer

_POLL_MS = 60
_MB = 1024 * 1024

_tls = threading.local()
_lock = threading.Lock()
_pools = {}
_jobs = set()       # running jobs (also keeps them alive until they finish)
_waiting = 0


# ═══════════════════════════════════════════════════════════════════════
# Machine capacity
# ═══════════════════════════════════════════════════════════════════════
def cpu_count():
    """CPUs this process may really use (Linux: CPU affinity and container quota)."""
    try:
        n = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        n = os.cpu_count() or 2
    try:
        with open('/sys/fs/cgroup/cpu.max') as f:
            quota, period = f.read().split()[:2]
        if quota != 'max':
            n = min(n, max(1, int(int(quota) / int(period))))
    except (OSError, ValueError):
        pass
    return max(1, n)


def free_memory_mb():
    """Memory available now, in MB (None when it cannot be read)."""
    try:
        with open('/proc/meminfo') as f:
            for line in f:
                if line.startswith('MemAvailable:'):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    if os.name == 'nt':
        try:
            import ctypes

            class _Mem(ctypes.Structure):
                _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in (
                        'ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile', 'ullAvailPageFile',
                        'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual')]
            m = _Mem()
            m.dwLength = ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return int(m.ullAvailPhys // _MB)
        except Exception:
            pass
    return None


def pool_size(kind):
    """Threads of a pool. Both kinds mostly wait for the network, so a few are enough; a
    machine with few CPUs or little free memory gets fewer."""
    cpus, mem = cpu_count(), free_memory_mb()
    n = min(6 if kind == 'rede' else 8, max(2, cpus))
    if mem is not None and mem < 1024:
        n = min(n, 2)
    elif mem is not None and mem < 2048:
        n = min(n, 4)
    return n


def _init_gdal_thread():
    """One thread per GDAL operation here: the parallelism is already in the pool."""
    try:
        from osgeo import gdal
        gdal.SetThreadLocalConfigOption('GDAL_NUM_THREADS', '1')
    except Exception:
        pass


def _pool(kind):
    with _lock:
        if kind not in _pools:
            _pools[kind] = ThreadPoolExecutor(
                max_workers=pool_size(kind), thread_name_prefix=f'SampleDesign-{kind}',
                initializer=_init_gdal_thread if kind == 'gdal' else None)
        return _pools[kind]


# ═══════════════════════════════════════════════════════════════════════
# Cancellation (called from the worker functions)
# ═══════════════════════════════════════════════════════════════════════
class Cancelled(Exception):
    pass


def cancelled():
    ev = getattr(_tls, 'cancel', None)
    return ev is not None and ev.is_set()


def check():
    """Stops the worker function when its job was cancelled."""
    if cancelled():
        raise Cancelled()


def pause(seconds):
    """time.sleep() that ends at once when the job is cancelled."""
    ev = getattr(_tls, 'cancel', None)
    if ev is None:
        ev = threading.Event()
    ev.wait(seconds)
    check()


def _run(event, fn, args):
    _tls.cancel = event
    try:
        check()
        return fn(*args)
    finally:
        _tls.cancel = None


# ═══════════════════════════════════════════════════════════════════════
# Jobs
# ═══════════════════════════════════════════════════════════════════════
class Job(QObject):
    """
    Runs {key: (function, *args)} in a pool. On the main thread it calls:
      on_result(key, value)         each task that worked, as soon as it ends
      on_progress(done, total)      whenever the number of finished tasks changes
      on_done(results, errors)      at the end: {key: value}, {key: exception}
    After cancel() nothing else is called.
    """

    def __init__(self, tasks, pool='rede', on_done=None, on_result=None, on_progress=None):
        super().__init__()
        self._event = threading.Event()
        self._on_done, self._on_result, self._on_progress = on_done, on_result, on_progress
        self.results, self.errors = {}, {}
        self._total = len(tasks)
        self._last = -1
        self.finished = False
        ex = _pool(pool)
        self._futures = {k: ex.submit(_run, self._event, t[0], t[1:]) for k, t in tasks.items()}
        self._timer = QTimer(self)
        self._timer.setInterval(_POLL_MS)
        self._timer.timeout.connect(self._poll)
        _jobs.add(self)
        self._timer.start()

    def running(self):
        return not self.finished

    def cancel(self):
        if self.finished:
            return
        self._event.set()
        for f in self._futures.values():
            f.cancel()
        self._end()

    def _end(self):
        self.finished = True
        self._timer.stop()
        self._futures = {}
        _jobs.discard(self)

    def _call(self, fn, *args):
        if fn is None:
            return
        try:
            fn(*args)
        except Exception:   # an error in a callback must not leave the job running for ever
            traceback.print_exc()

    def _poll(self):
        if self.finished:
            return
        for k in [k for k, f in self._futures.items() if f.done()]:
            f = self._futures.pop(k)
            try:
                value = f.result()
            except (CancelledError, Cancelled) as e:
                self.errors[k] = e
                continue
            except Exception as e:
                self.errors[k] = e
                continue
            self.results[k] = value
            self._call(self._on_result, k, value)
            if self.finished:      # cancelled by the callback
                return
        done = self._total - len(self._futures)
        if done != self._last:
            self._last = done
            self._call(self._on_progress, done, self._total)
            if self.finished:
                return
        if not self._futures:
            results, errors = self.results, self.errors
            self._end()
            self._call(self._on_done, results, errors)


def waiting():
    """True while run_wait() holds the interface (timers skip their work then)."""
    return _waiting > 0


def run_wait(tasks, pool='rede', on_progress=None):
    """
    Runs the tasks and returns (results, errors) when all end. The window keeps answering the
    system and repainting; mouse and keyboard wait, so nothing can start in the middle.
    """
    global _waiting
    if not tasks:
        return {}, {}
    loop = QEventLoop()
    out = {}

    def done(results, errors):
        out['r'], out['e'] = results, errors
        loop.quit()

    job = Job(tasks, pool, on_done=done, on_progress=on_progress)
    _waiting += 1
    try:
        loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    finally:
        _waiting -= 1
        if job.running():          # the application is closing
            job.cancel()
    if 'r' not in out:
        raise RuntimeError('operação interrompida')
    return out['r'], out['e']


def call_wait(fn, *args, pool='rede'):
    """One function in the background; returns its value or raises its error."""
    results, errors = run_wait({0: (fn,) + args}, pool)
    if 0 in errors:
        raise errors[0]
    return results[0]


def shutdown():
    """Cancels everything (plugin unloaded or QGIS closing)."""
    for job in list(_jobs):
        job.cancel()
    with _lock:
        pools = list(_pools.values())
        _pools.clear()
    for p in pools:
        p.shutdown(wait=False, cancel_futures=True)
