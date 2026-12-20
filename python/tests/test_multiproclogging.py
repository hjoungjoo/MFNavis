import pytest
import tempfile
import os
import logging
import PiFinder.multiproclogging as mpl

from io import StringIO
from multiprocessing import Queue, Process


def test_mpl_without_config():
    # Should not throw an error.
    mpl.MultiprocLogging()


def test_mpl_with_empty_config():
    empty_config = """
    {
        "version": 1,
        "disable_existing_loggers": false
    }
    """
    f = StringIO(empty_config)
    Mpl = mpl.MultiprocLogging()
    Mpl.read_config(f)


def test_mpl_file_not_found_exception():
    try:
        mpl.MultiprocLogging(log_conf="file_does_not_exist")
        pytest.fail("Should have raised a FileNotFoundError")
    except FileNotFoundError:
        pass


def log_a_thing(q: Queue):
    mpl.MultiprocLogging.configurer(q)
    logging.getLogger().setLevel(logging.DEBUG)
    logging.getLogger("SeparateProcess").info("A thing")


def test_configurer_enqueuing():
    q = Queue()
    logProc = Process(target=log_a_thing, args=(q,))
    logProc.start()
    logProc.join()
    # There should be one log record in the queue:
    rec = q.get_nowait()
    assert rec is not None, "Rec should be an object"
    assert rec.name == "SeparateProcess", "Name in log record is wrong"
    assert rec.levelno == logging.INFO, "Level in log record is wrong"
    assert rec.message == "A thing", "msg in log record is wrong"
    assert q.empty()


def test_mpl_end_to_end():
    with tempfile.TemporaryDirectory() as d:
        logging.getLogger().setLevel(logging.DEBUG)
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q = Mpl.get_queue()
        Mpl.start()
        logProc = Process(name="Proc1", target=log_a_thing, args=(q,))
        logProc.start()
        logProc.join()
        Mpl.join()
        str = open(log_file, "r").read()
        assert "SeparateProcess" in str
        assert "INFO" in str
        assert "A thing" in str
        assert "Proc1" in str


def test_log_display_name_preserves_legacy_paths(tmp_path):
    log_file = tmp_path / "test.log"
    sink = mpl.MultiprocLogging(out_file=log_file)
    queue = sink.get_queue()
    sink.start()
    queue.put(
        logging.LogRecord(
            "PiFinder.camera", logging.INFO, "", 0, "PiFinder_data", (), None
        )
    )
    sink.join()
    assert "MFNavis.camera:INFO:PiFinder_data" in log_file.read_text()


def test_mpl_2procs():
    with tempfile.TemporaryDirectory() as d:
        logging.getLogger().setLevel(logging.DEBUG)
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q1 = Mpl.get_queue()
        q2 = Mpl.get_queue()
        Mpl.start()
        logProc1 = Process(name="Proc1", target=log_a_thing, args=(q1,))
        logProc2 = Process(name="Proc2", target=log_a_thing, args=(q2,))
        logProc1.start()
        logProc2.start()
        logProc1.join()
        logProc2.join()
        Mpl.join()
        str = open(log_file, "r").read()
        assert "SeparateProcess" in str
        assert "INFO" in str
        assert "A thing" in str
        assert "Proc1" in str
        assert "Proc2" in str
        # print(str)
        # assert False


def log_2things(q: Queue):
    mpl.MultiprocLogging.configurer(q)
    logging.getLogger().setLevel(logging.DEBUG)
    logging.getLogger("SeparateName").info("2 things: first")
    logging.getLogger("OtherName").debug("2 things:second")


def test_2logs_2procs():
    with tempfile.TemporaryDirectory() as d:
        logging.getLogger().setLevel(logging.DEBUG)
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q1 = Mpl.get_queue()
        q2 = Mpl.get_queue()
        Mpl.start()
        logProc1 = Process(name="Proc1", target=log_2things, args=(q1,))
        logProc2 = Process(name="Proc2", target=log_2things, args=(q2,))
        logProc1.start()
        logProc2.start()
        logProc1.join()
        logProc2.join()
        Mpl.join()
        str = open(log_file, "r").read()
        assert "SeparateName" in str
        assert "OtherName" in str
        assert "INFO" in str
        assert "2 things" in str
        assert "first" in str
        assert "second" in str
        assert "Proc1" in str
        assert "Proc2" in str
        # print(str)
        # assert False


def test_beforestart():
    logging.getLogger().setLevel(logging.DEBUG)
    with tempfile.TemporaryDirectory() as d:
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)

        # Log to the initial queque before starting MultiprocLogging ...
        q = Mpl.get_queue()
        mpl.MultiprocLogging.configurer(q)
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("before").info("A log message")

        # ... then start the logging process and log something.
        Mpl.start(initial_queue=q)
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("after").info("Another msg")

        # Both messages should now be in the log file.
        Mpl.join()
        str = open(log_file, "r").read()
        assert "before" in str
        assert "after" in str
        assert "A log message" in str
        assert "Another msg" in str
        # print(str)
        # assert False


def test_join_drains_all_registered_queues(tmp_path):
    """An early end marker must not discard another producer's backlog."""
    log_file = tmp_path / "drained.log"
    logger = mpl.MultiprocLogging(out_file=log_file)
    first = logger.get_queue()
    second = logger.get_queue()
    first.put(None)
    second.put(
        logging.LogRecord(
            "SecondProducer", logging.INFO, __file__, 0, "Pending record", (), None
        )
    )
    logger.start(initial_queue=first)
    logger.join()
    assert "SecondProducer" in log_file.read_text()
    assert "Pending record" in log_file.read_text()


def test_join_detaches_handlers_for_stopped_sink(tmp_path):
    logger = mpl.MultiprocLogging(out_file=tmp_path / "stopped.log")
    logger.get_queue()
    logger.start()
    logger.join()

    assert not any(
        isinstance(handler, logging.handlers.QueueHandler)
        and handler.queue in logger._queues
        for handler in logging.getLogger().handlers
    )
    # Later log calls must not enqueue into an abandoned pipe.
    logging.getLogger("AfterJoin").info("Consumer has stopped")
