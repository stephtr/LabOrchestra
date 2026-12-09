"""The server notices at its start that the previous run did not end properly."""

import json
import time
import urllib.request

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, wait_for

SAID = "did not shut down properly"


def logged(data):
    return "".join(f.read_text() for f in (data / "logs").glob("*.jsonl")) if (data / "logs").exists() else ""


def start(workspace, data):
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    with laborchestra.connect(url, PASSPHRASE) as lab:  # waits until it answers
        lab.list_procedures()
    return process, log, url


def shutdown(url, process):
    """The way the tray app ends the server (a terminate is a hard kill on Windows)."""
    request = urllib.request.Request(url + "/api/shutdown", method="POST", headers={"Authorization": f"Bearer {PASSPHRASE}"})
    urllib.request.urlopen(request, timeout=10).close()
    process.wait(60)


def test_a_run_that_was_killed_is_reported_at_the_next_start_and_a_regular_one_is_not(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))

    # first start: nothing before it
    process, log, url = start(workspace, data)
    assert (data / "running.json").exists()
    assert SAID not in logged(data)
    process.kill()  # no chance to say goodbye
    process.wait()
    log.close()
    assert (data / "running.json").exists()

    # second start: the marker of the killed run is there
    process, log, url = start(workspace, data)
    wait_for(lambda: SAID in logged(data), message="the warning about the previous run")
    shutdown(url, process)  # a regular shutdown
    log.close()
    assert not (data / "running.json").exists()

    # third start: the regular shutdown left nothing, so nothing is reported again
    before = logged(data).count(SAID)
    process, log, url = start(workspace, data)
    time.sleep(1)
    assert logged(data).count(SAID) == before
    shutdown(url, process)
    log.close()
