import json
import logging

import pytest

from ksef_hub.logging_setup import configure_logging


@pytest.fixture(autouse=True)
def _restore_logging() -> object:
    root = logging.getLogger()
    arq = logging.getLogger("arq")
    saved = (root.handlers[:], root.level, arq.handlers[:], arq.propagate)
    yield
    root.handlers[:], level, arq.handlers[:], arq.propagate = saved
    root.setLevel(level)


def test_arq_lines_are_logged_once_as_json(capsys: pytest.CaptureFixture[str]) -> None:
    # What the arq CLI does before our worker startup runs.
    logging.getLogger("arq").addHandler(logging.StreamHandler())

    configure_logging("json")
    logging.getLogger("arq.worker").info("job done", extra={"job": "send:1"})

    captured = capsys.readouterr()
    lines = [line for line in (captured.out + captured.err).splitlines() if line]
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["logger"] == "arq.worker"
    assert record["job"] == "send:1"
    assert logging.getLogger("arq").handlers == []
