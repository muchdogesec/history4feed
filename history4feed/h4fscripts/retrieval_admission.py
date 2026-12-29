"""Disk and broker checks for native reviewed registration retrieval."""

from pathlib import Path
import re
from time import monotonic, sleep

from kombu.exceptions import OperationalError
from redis.exceptions import RedisError

DISKSTATS = Path("/proc/diskstats")
DISK_BUSY_LIMIT = 0.85
DISK_SAMPLE_SECONDS = 5


def disk_busy_ticks(devices):
    readings = {}
    for line in DISKSTATS.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 13:
            device = f"{fields[0]}:{fields[1]}"
            if device in devices:
                readings[device] = int(fields[12])
    if readings.keys() != devices or any(ticks < 0 for ticks in readings.values()):
        raise ValueError("Configured database disk counters are invalid or unavailable")
    return readings


def reviewed_registration_disk_available(devices):
    """Allow initial worker assignment only after a fresh complete disk sample."""
    if not isinstance(devices, (tuple, list, frozenset)) or not devices or not all(
        isinstance(device, str) and re.fullmatch(r"[0-9]+:[0-9]+", device) for device in devices
    ):
        return False
    selected = frozenset(devices)
    try:
        started = monotonic()
        before = disk_busy_ticks(selected)
        sleep(DISK_SAMPLE_SECONDS)
        after = disk_busy_ticks(selected)
        elapsed_ms = (monotonic() - started) * 1000
    except (OSError, ValueError):
        return False
    return all(0 <= after[device] - before[device] < elapsed_ms * DISK_BUSY_LIMIT for device in selected)


def ready_queue_depth(app, queue):
    """Count all ready Redis priorities on the matching reader and writer."""
    read_url = app.conf.broker_read_url
    if not (
        isinstance(read_url, str) and read_url.startswith(("redis://", "rediss://"))
        and ";" not in read_url and read_url == app.conf.broker_write_url
    ):
        return None
    options = dict(app.conf.broker_transport_options or {})
    options.update(socket_timeout=1, socket_connect_timeout=1, retry_on_timeout=False)
    try:
        with app.connection_for_read(connect_timeout=1, transport_options=options) as broker:
            broker.ensure_connection(max_retries=0, timeout=2)
            channel = broker.channel()
            try:
                with channel.client.pipeline(transaction=False) as pipe:
                    priorities = tuple(channel.priority_steps)
                    for priority in priorities:
                        pipe.llen(channel._q_for_pri(queue, priority))
                    depths = pipe.execute()
            finally:
                channel.close()
    except (OperationalError, OSError, RedisError, AttributeError, TypeError, ValueError):
        return None
    if len(depths) != len(priorities) or not depths or any(type(depth) is not int or depth < 0 for depth in depths):
        return None
    return sum(depths)
