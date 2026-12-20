#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module provides a sink process for all logging in MFNavis

Due to `logging` not being compatible out of the box with concurrency using processes, the logging cookbook recommends to use
the approach implemented here: A single process that is fed log records using `Queue`s.
"""

import multiprocessing.queues
from pathlib import Path
from multiprocessing import Queue, Process
import multiprocessing
from queue import Empty
from time import sleep
from typing import TextIO, List, Optional
import json5
import logging
import logging.config
import logging.handlers

from PiFinder.branding import PRODUCT_NAME


class MultiprocLogging:
    """
    Class implementing the approach for multi process logging, explained here:
    https://docs.python.org/dev/howto/logging-cookbook.html#logging-to-a-single-file-from-multiple-processes

    log_conf: the logging configuration file to read in and apply (when instantiating)
    out_file: the log file to write to.
    formatter: the format specification used to log records to the file.

    Shortcomings
    ------------
     * The implememtation assumes that the log configuration read in is propagated to new processes. **This is not true on Windows!**

    Prerequisite
    ------------
      * You should have all your logging configuration in a single configuration file, that applies to all processes!

    How to use this
    ===============

     0) In the main process of your software, create an instance of this class,
        passing in the location of your logging configuration file and which logfile to use.
     1) Retrieve the needed queues from this instance, using `get_queue()`.
        The respective queues need to be passed on to the processes, see 3)
     2) Before spawning any other processes, `start()` the log storage in a separate process.
     2) when starting up each process, pass in the queues retrieved in step 1)
        This should a different queue for each process.
     3) In the newly running process, call `MultiprocLogging.configurer(queue)`, which then applies the logging configuration to forward
        to the log process writing to the file.

    If you want to also capture all logging before you start the logging process (step 2), you can call configurer() also in the main process
    Note that calls to get_queue() _after_ starting do **not** propagate to the logging process. So you have to create all queues you need beforehand.

    Note that timestamps are generated on creation of the log record (when you call `debug()` and friends), they may not be in order in the log file though.

    Implementation note
    -------------------

    The class calls the respective loggers `handle()`  method, so in order to avoid an endless logging loop (where calling `handle` results in a new entry in the queue),
    all handlers propagated from the main process are discarded in the logging process and only the filehandler is used.
    """

    def __init__(
        self,
        log_conf: Optional[Path] = None,
        out_file: Optional[Path | str] = None,
        formatter: str = "%(asctime)s %(processName)s-%(name)s:%(levelname)s:%(message)s",
        console_only: bool = False,
    ):
        self._queues: List[Queue] = []
        self._log_conf_file = log_conf
        self._log_output_file = Path(out_file) if out_file is not None else None
        self._formatter = formatter
        self._console_only = console_only
        self._proc: Optional[Process] = None

        self.apply_config()
        if console_only:
            logging.getLogger().setLevel(logging.DEBUG)

    def apply_config(self):
        if self._log_conf_file is not None:
            with open(self._log_conf_file, "r") as f:
                self.read_config(f)

    def start(self, initial_queue: Optional[Queue] = None):
        assert self._proc is None, "You should only start once!"
        assert (
            len(self._queues) >= 1
        ), "No queues in use. You should have requested at least one queue."

        # Create the main-process queue BEFORE starting the sink so the sink
        # receives it in its queue list and monitors it.
        queue = initial_queue if initial_queue is not None else self.get_queue()

        self._proc = Process(
            target=self._run_sink,
            args=(
                None if self._console_only else self._log_output_file,
                self._queues,
            ),
        )
        # Start separate process that consumes from the queues.
        self._proc.start()
        # Now in this process we can divert logging to the newly created class
        MultiprocLogging.configurer(queue)

    def join(self):
        assert self._proc is not None, "You didn't start first!"
        # Stop this process writing into queues whose consumer is shutting
        # down. Otherwise later logs fill the pipe and the queue feeder's
        # interpreter-exit join waits forever.
        root_logger = logging.getLogger()
        for handler in root_logger.handlers.copy():
            if (
                isinstance(handler, logging.handlers.QueueHandler)
                and handler.queue in self._queues
            ):
                root_logger.removeHandler(handler)
                handler.close()
        # Close each producer queue after its pending records. A marker on
        # just the first queue can overtake records in the other queues.
        for queue in self._queues:
            queue.put(None)
        self._proc.join()
        for queue in self._queues:
            queue.close()
            queue.join_thread()

    def _run_sink(self, output: Optional[Path], queues: List[Queue]):
        """
        This is the process that consumes every log message (sink)

        All log messages send here over queues will be passed by this method to the log handlers that write it out to the single log file.
        This is started in start().
        """

        # To avoid an endless loop, remove handlers from root logger.
        # e.g. if a QueueHandler was inherited from the main process,
        rLogger = logging.getLogger()
        hdlrs = rLogger.handlers.copy()
        for hdlr in hdlrs:
            rLogger.removeHandler(hdlr)

        if output is None:
            import sys

            h: logging.Handler = logging.StreamHandler(sys.stderr)
            rLogger.setLevel(logging.DEBUG)
            rLogger.warning("Starting logging process (console only, no file output)")
        else:
            # The log dir lives on tmpfs by default (utils.log_dir), so keep
            # the rotation footprint modest: 20 MB x (1 active + 3 backups).
            output.parent.mkdir(parents=True, exist_ok=True)
            h = logging.handlers.RotatingFileHandler(
                output, maxBytes=20 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            rLogger.warning("Starting logging process")
            rLogger.warning("Logging to %s", output)
        f = logging.Formatter(self._formatter)
        h.setFormatter(f)
        rLogger.addHandler(h)

        # import logging_tree
        # logging_tree.printout()

        # Consume log messages and store them in output log file
        active_queues = list(queues)
        while active_queues:
            empties = 0
            for q in list(active_queues):
                try:
                    rec = q.get(block=False)
                    if rec is None:  # This queue has been drained.
                        active_queues.remove(q)
                        continue
                    logger = logging.getLogger(rec.name)
                    # Preserve logger routing and any paths in the message itself.
                    if rec.name.startswith("PiFinder."):
                        rec.name = PRODUCT_NAME + rec.name[len("PiFinder") :]
                    logger.handle(rec)
                except Empty:
                    empties += 1
            if active_queues and empties == len(active_queues):
                sleep(0.1)  # No log messages in any queue, so sleep 100 ms.

    def get_queue(self):
        """
        Retreive a new queue, for creating another process

        This method will register the queue so that the process that writes out log messages to a single log file, will consume log records from it.
        """

        new_queue = Queue()
        self._queues.append(new_queue)
        return new_queue

    @staticmethod
    def configurer(queue: Queue):
        """
        Setup the passed queue as target for log messages

        This method needs to be called once in each process, so that log records get forwarded to the single process writing
        log messages.
        """
        import os

        assert queue is not None, "You passed a None to configurer! You cannot do that"
        assert isinstance(
            queue, multiprocessing.queues.Queue
        ), "That's not a Queue! You have to pass a queue"

        log_conf_file = Path("pifinder_logconf.json")
        with open(log_conf_file, "r") as logconf:
            config = json5.load(logconf)
            logging.config.dictConfig(config)

        root = logging.getLogger()
        if os.environ.get("MFNAVIS_DEBUG_NO_FILE_LOGS"):
            root.setLevel(logging.DEBUG)

        h = logging.handlers.QueueHandler(queue)
        root.addHandler(h)

    def set_log_conf_file(self, config: Path) -> None:
        self._log_conf_file = config
        if not self._log_conf_file.exists():
            raise FileNotFoundError(
                "Configuration file passed to set_log_conf_file() does not exist."
            )

        # Read in configuration
        with open(self._log_conf_file, "r") as f:
            self.read_config(f)

    def get_log_conf_file(self) -> Optional[Path]:
        """
        Retrieve the path of the log file, that is used.
        """
        return self._log_conf_file

    def read_config(self, file: TextIO):
        """
        Read logging configuration from the specified file handle and apply it.
        """
        config = json5.load(file)
        logging.config.dictConfig(config)
