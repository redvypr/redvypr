"""Devices must work and end even if nobody reads their statusqueue (no gui)."""
import multiprocessing
import queue
import time

from redvypr.device import DeviceStatusQueue, run_device


def chatty_device(device_info, config, dataqueue, datainqueue, statusqueue):
    for i in range(config['n']):
        statusqueue.put({'i': i, 'data': 'x' * config['size']})
        statusqueue.put_nowait({'i': i})
    dataqueue.put('done')


def test_full_queue_does_not_block():
    statusqueue = queue.Queue(maxsize=3)
    wrapped = DeviceStatusQueue(statusqueue)
    for i in range(10):
        wrapped.put(i)
    assert [statusqueue.get_nowait() for _ in range(3)] == [7, 8, 9]  # the newest are kept
    assert wrapped.empty()


def test_process_ends_without_reader():
    dataqueue, datainqueue, statusqueue = [multiprocessing.Queue(maxsize=100) for _ in range(3)]
    process = multiprocessing.Process(target=run_device, args=(
        chatty_device, {}, {'n': 500, 'size': 10000}, dataqueue, datainqueue, statusqueue))
    process.start()
    try:
        assert dataqueue.get(timeout=60) == 'done'
        process.join(30)
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.terminate()


def test_process_with_reader_gets_everything():
    dataqueue, datainqueue, statusqueue = [multiprocessing.Queue(maxsize=1000) for _ in range(3)]
    process = multiprocessing.Process(target=run_device, args=(
        chatty_device, {}, {'n': 20, 'size': 100000}, dataqueue, datainqueue, statusqueue))
    process.start()
    received = []
    while len(received) < 40:
        received.append(statusqueue.get(timeout=60))
        time.sleep(0.01)
    process.join(30)
    assert process.exitcode == 0 and received[-1] == {'i': 19}
