"""A state that is too large to follow (a history, a spectrum) is an error in the log, once; the update is still sent."""

import logging
from types import SimpleNamespace

from laborchestra._schema import MAX_STATE_LIST, MAX_STATE_VALUES, state_size_problems
from laborchestra.worker import Worker


def test_current_values_and_short_lists_are_fine():
    assert state_size_problems({"channels": [{"pressure": 1e-7, "status": "ok"}] * 8, "peaks": [0.1] * MAX_STATE_LIST}) == []


def test_a_long_list_is_named_by_its_path_without_its_length():
    state = {"sensors": [{"name": "a", "history": [[t, 1.0] for t in range(1440)]}]}
    problems = state_size_problems(state)
    assert problems == [f"sensors.0.history is a list of more than {MAX_STATE_LIST} elements"]
    state["sensors"][0]["history"].append([1440, 1.0])
    assert state_size_problems(state) == problems  # growing is the same problem


def test_many_values_in_all_are_a_problem_even_when_no_list_is_long():
    state = {f"group_{g}": [{"v": 1.0, "w": 2.0}] * 400 for g in range(MAX_STATE_VALUES // 400)}
    assert state_size_problems(state) == [f"the state holds more than {MAX_STATE_VALUES} values"]


def test_the_worker_reports_it_once_as_an_error_and_says_when_it_is_fixed(caplog):
    fake = SimpleNamespace(_size_problems=set())
    big = {"history": list(range(MAX_STATE_LIST + 1))}
    with caplog.at_level(logging.INFO, logger="laborchestra.worker"):
        Worker._check_size(fake, big)
        Worker._check_size(fake, big)
        Worker._check_size(fake, {"history": []})
    errors = [r for r in caplog.records if "too large" in r.getMessage()]
    assert len(errors) == 1 and errors[0].levelno == logging.ERROR
    assert any(r.getMessage() == "The state is small enough again" for r in caplog.records)
