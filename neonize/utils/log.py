import ctypes
import logging
import queue
import threading

from ..proto.Neonize_pb2 import LogEntry

try:
    from colorlog import ColoredFormatter
except Exception:
    ColoredFormatter = None

log = logging.getLogger(__name__)
_log_ = log

if ColoredFormatter:
    formatter = ColoredFormatter(
        "%(asctime)s.%(msecs)03d %(log_color)s[%(name)s %(levelname)s] - %(message)s%(reset)s",
        datefmt="%H:%M:%S",
        log_colors={
            "INFO": "cyan",
            "WARNING": "yellow",
            "ERROR": "red",
            "CRITICAL": "bold_red",
        },
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
else:
    stream_handler = logging.StreamHandler()

logging.basicConfig(
    format="%(asctime)s.%(msecs)03d [%(name)s %(levelname)s] - %(message)s",
    datefmt="%H:%M:%S",
    level=logging.INFO,
    handlers=[stream_handler],
)

clientlogger = logging.getLogger("whatsmeow.Client")
dblogger = logging.getLogger("Whatsmeow.Database")


_log_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=10000)


def _worker():
    while True:
        data = _log_queue.get()
        if data is None:
            _log_queue.task_done()
            break  # sentinel for shutdown
        try:
            log_msg = LogEntry.FromString(data)
            if log_msg.Name == "Client":
                log = clientlogger
            elif log_msg.Name == "Database":
                log = dblogger
            else:
                name = log_msg.Name.replace("/", ".")
                log = logging.getLogger(f"whatsmeow.{name}")
            level_fn = getattr(log, log_msg.Level.lower(), log.info)
            level_fn(log_msg.Message)
        except Exception:
            _log_.exception("Failed to handle WhatsMeow log")
        finally:
            _log_queue.task_done()


_thread = threading.Thread(target=_worker, daemon=True)
_thread.start()


def log_whatsmeow(binary: int, size: int):
    if not binary or size <= 0:
        return
    try:
        data = ctypes.string_at(binary, size)
        _log_queue.put_nowait(data)
    except queue.Full:
        pass
    except Exception:
        _log_.debug("failed to enqueue whatsmeow log", exc_info=True)


def shutdown_log_worker():
    _log_queue.put(None)
    _thread.join(timeout=5.0)
