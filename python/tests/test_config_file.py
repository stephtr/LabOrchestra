"""config.json: the server's saved settings. Environment variables and the command line win over it."""

import json
import os
import subprocess

import laborchestra
from helpers import CSPROJ, DOTNET, PASSPHRASE, build_server, free_port, wait_for

DLL = CSPROJ.parent / "bin" / "Release" / "net11.0" / "LabOrchestra.Server.dll"


def start(url, log, *arguments, **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("LABORCHESTRA_")}
    return subprocess.Popen([DOTNET, str(DLL), "--urls", url, *arguments], env={**clean, **env}, stdout=log.open("w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=log.parent)


def test_settings_come_from_the_file_and_the_environment_and_command_line_win(tmp_path):
    build_server()
    folder = tmp_path / "settings"
    folder.mkdir()
    (folder / "config.json").write_text(json.dumps({"version": 1, "workspace": "my-workspace", "recordings_dir": "measured", "data_dir": str(tmp_path / "data"), "passphrase": "from-the-file", "recording_numbering": False, "recordings_folder": "x"}))
    url = f"http://127.0.0.1:{free_port()}"
    process = start(url, tmp_path / "server.log", LABORCHESTRA_CONFIG_FILE=str(folder / "config.json"), LABORCHESTRA_PASSPHRASE=PASSPHRASE)
    try:
        lab = wait_for(lambda: laborchestra.connect(url, PASSPHRASE), 60, "the server")  # the environment's passphrase wins over the file's
        with lab:
            assert lab._run(lab._async._hub.invoke("get_info"))["workspace"] == str(folder / "my-workspace")  # relative to the file, not to where it was started
            lab.start_recording("kept")
            lab.stop_recording()
        assert (folder / "measured" / "kept.yaml").exists()
        assert (folder / "my-workspace").is_dir()  # made at the first start
    finally:
        process.terminate()
        process.wait(30)
    assert "does not know" in (tmp_path / "server.log").read_text() and "recordings_folder" in (tmp_path / "server.log").read_text()  # a typing mistake is reported
    url = f"http://127.0.0.1:{free_port()}"
    # the command line takes kebab-case too (--config-file next to --config_file)
    process = start(url, tmp_path / "second.log", "--config-file", str(folder / "config.json"), "--workspace", str(tmp_path / "other"), "--passphrase", PASSPHRASE)
    try:
        with wait_for(lambda: laborchestra.connect(url, PASSPHRASE), 60, "the server") as lab:
            assert lab._run(lab._async._hub.invoke("get_info"))["workspace"] == str(tmp_path / "other")  # the command line wins
    finally:
        process.terminate()
        process.wait(30)


def test_a_file_that_cannot_be_used_stops_the_start_with_a_message_and_stays_as_it_is(tmp_path):
    build_server()
    file = tmp_path / "config.json"
    data = json.dumps(str(tmp_path / "data"))
    for text, message in [("{not json", "is not valid"), ('{"version": 99}', "format version 99"), ('{"workspace": ["a"]}', "must be a single value"), ("[1]", "an object of settings"),
                          ('{"urls": "x", // mine\n "version": 1}', "has a comment (line 1)"), ('{"version": 1,}', "comma after the last item of a list or object (line 1)"),
                          ('{"data_dir": ' + data + ', "history_days": "many"}', 'The setting history_days is "many", but it takes a number of days')]:
        file.write_text(text)
        done = subprocess.run([DOTNET, str(DLL), "--config_file", str(file), "--urls", f"http://127.0.0.1:{free_port()}"], capture_output=True, text=True, timeout=60)
        assert done.returncode == 2 and message in done.stderr, (text, done.stderr)
        assert file.read_text() == text
