"""Bounded isolated operations share a lifetime-scoped installation lease."""

from collections.abc import Callable, Generator, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.session import Lease, session


class Workers:
    def __init__(self, runtime: Runtime, jobs: int, lease: Lease):
        self.runtime = runtime
        self.jobs = jobs
        self._lease = lease
        self._executor = ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="plaineda-native")

    def map[T, R](self, operation: Callable[[Runtime, T], R], items: Iterable[T]) -> tuple[R, ...]:
        """Submit at most jobs operations; detect failures without waiting in input order."""
        if self._lease.cancelled.is_set():
            raise PlainEDAError("NATIVE_POOL_CLOSED", "The native worker pool is unavailable.")
        iterator = enumerate(items)
        pending: dict[Future[R], int] = {}
        results: dict[int, R] = {}

        def enqueue() -> None:
            item = next(iterator, None)
            if item is not None:
                index, value = item
                pending[self._executor.submit(operation, self.runtime, value)] = index

        try:
            for _ in range(self.jobs):
                enqueue()
            while pending:
                completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in completed:
                    results[pending.pop(future)] = future.result()
                for _ in completed:
                    enqueue()
        except BaseException:
            self._lease.cancel()
            for future in pending:
                future.cancel()
            raise
        return tuple(results[index] for index in sorted(results))

    def close(self) -> None:
        self._lease.cancel()
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._lease.close()


@contextmanager
def pool(runtime: Runtime, jobs: int) -> Generator[Workers]:
    if type(jobs) is not int or not 1 <= jobs <= 8:
        raise PlainEDAError(
            "INVALID_NATIVE_WORKERS", "Choose between one and eight native workers."
        )
    if runtime.lease is not None:
        raise PlainEDAError(
            "NATIVE_POOL_NESTED", "A worker cannot create a nested installation pool."
        )
    with session(runtime.root, runtime.timeout):
        lease = Lease(runtime.root, jobs)
        workers = Workers(replace(runtime, lease=lease), jobs, lease)
        try:
            yield workers
        finally:
            workers.close()
