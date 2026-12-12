import asyncio
import threading

import pytest

from patchvis.domain.errors import AppError
from patchvis.infrastructure.executor import BoundedExecutor


def test_saturation_and_queued_cancellation_relinquish_admission():
    async def scenario():
        executor = BoundedExecutor(slots=1, waiting=1)
        started, release = threading.Event(), threading.Event()
        queued_started = threading.Event()

        def blocking():
            started.set()
            assert release.wait(5)
            return "first"

        def queued():
            queued_started.set()
            return "queued"

        first = asyncio.create_task(executor.run(blocking))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            pending = asyncio.create_task(executor.run(queued))
            await asyncio.sleep(0)
            assert not queued_started.is_set()
            with pytest.raises(AppError) as error:
                await executor.run(lambda: None)
            assert (error.value.code, error.value.status, error.value.retryable) == ("busy_retryable", 429, True)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert not queued_started.is_set()
            replacement = asyncio.create_task(executor.run(lambda: "replacement"))
            await asyncio.sleep(0)
            release.set()
            assert await first == "first"
            assert await replacement == "replacement"
            assert executor._admitted == 0
        finally:
            release.set()
            await executor.close()

    asyncio.run(scenario())


def test_running_cancellation_keeps_slot_until_thread_finishes():
    async def scenario():
        executor = BoundedExecutor(slots=1, waiting=0)
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def blocking():
            started.set()
            assert release.wait(5)
            finished.set()
            return 123

        task = asyncio.create_task(executor.run(blocking))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(AppError) as error:
                await executor.run(lambda: "would oversubscribe")
            assert error.value.code == "busy_retryable"
            assert not finished.is_set()
            release.set()
            await asyncio.wait_for(executor._idle.wait(), timeout=3)
            assert finished.is_set()
            assert await executor.run(lambda value, *, increment: value + increment, 3, increment=4) == 7
        finally:
            release.set()
            await executor.close()

    asyncio.run(scenario())


def test_close_drains_running_and_waiting_tasks_and_rejects_new_work():
    async def scenario():
        executor = BoundedExecutor(slots=1, waiting=1)
        started, release = threading.Event(), threading.Event()
        completed = []

        def blocking():
            started.set()
            assert release.wait(5)
            completed.append("running")
            return 1

        def queued():
            completed.append("waiting")
            return 2

        first = asyncio.create_task(executor.run(blocking))
        assert await asyncio.to_thread(started.wait, 3)
        second = asyncio.create_task(executor.run(queued))
        await asyncio.sleep(0)
        closing = asyncio.create_task(executor.close())
        try:
            await asyncio.sleep(0)
            assert not closing.done()
            with pytest.raises(AppError) as error:
                await executor.run(lambda: None)
            assert error.value.code == "executor_closed"
            release.set()
            assert await first == 1
            assert await second == 2
            await closing
            await executor.close()
            assert completed == ["running", "waiting"]
            assert executor._closed
            assert executor._admitted == 0
        finally:
            release.set()
            await executor.close()

    asyncio.run(scenario())


def test_cancelled_close_waiter_does_not_abandon_cleanup():
    async def scenario():
        executor = BoundedExecutor(slots=1, waiting=0)
        started, release = threading.Event(), threading.Event()

        def blocking():
            started.set()
            assert release.wait(5)

        task = asyncio.create_task(executor.run(blocking))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            closing = asyncio.create_task(executor.close())
            await asyncio.sleep(0)
            closing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await closing
            assert not executor._closed
            release.set()
            await task
            await executor.close()
            assert executor._closed
        finally:
            release.set()
            await executor.close()

    asyncio.run(scenario())


def test_failed_or_abandoned_call_does_not_leak_capacity_or_exception():
    async def scenario():
        executor = BoundedExecutor(slots=1, waiting=0)
        started, release = threading.Event(), threading.Event()
        unhandled = []
        loop = asyncio.get_running_loop()
        previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda loop, context: unhandled.append(context))

        def failed():
            raise AppError("test_failure", "expected failure")

        def abandoned():
            started.set()
            assert release.wait(5)
            raise RuntimeError("request has already been cancelled")

        try:
            with pytest.raises(AppError, match="expected failure"):
                await executor.run(failed)
            assert await executor.run(lambda: 42) == 42
            task = asyncio.create_task(executor.run(abandoned))
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()
            await executor.close()
            assert executor._admitted == 0
            assert not unhandled
        finally:
            release.set()
            await executor.close()
            loop.set_exception_handler(previous_handler)

    asyncio.run(scenario())


def test_two_worker_slots_run_in_parallel_without_blocking_event_loop():
    async def scenario():
        executor = BoundedExecutor(slots=2, waiting=2)
        release, two_running = threading.Event(), threading.Event()
        state_lock = threading.Lock()
        active = maximum = 0
        event_loop_thread = threading.get_ident()
        worker_threads = set()

        def blocking(value):
            nonlocal active, maximum
            with state_lock:
                active += 1
                maximum = max(maximum, active)
                worker_threads.add(threading.get_ident())
                if active == 2:
                    two_running.set()
            try:
                assert release.wait(5)
                return value
            finally:
                with state_lock:
                    active -= 1

        tasks = [asyncio.create_task(executor.run(blocking, index)) for index in range(4)]
        try:
            assert await asyncio.to_thread(two_running.wait, 3)
            with pytest.raises(AppError) as error:
                await executor.run(lambda: None)
            assert error.value.code == "busy_retryable"
            release.set()
            assert await asyncio.gather(*tasks) == [0, 1, 2, 3]
            assert maximum == 2
            assert len(worker_threads) == 2
            assert event_loop_thread not in worker_threads
        finally:
            release.set()
            await executor.close()

    asyncio.run(scenario())


def test_invalid_executor_capacity_is_an_application_error():
    for slots, waiting in [(0, 1), (-1, 1), (True, 1), (1.0, 1), (1, -1), (1, True)]:
        with pytest.raises(AppError):
            BoundedExecutor(slots, waiting)
