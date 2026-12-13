"""The chain for an analysis after a measurement: a tagged recording of an oscilloscope starts only the analysis that asked for that tag, which
reads the tags (the expected peak), averages the spectrum of the whole recording (Recording.spectrum) and reports the result."""

import json
import time

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for

ANALYSIS = '''from laborchestra import load_recording, procedure


@procedure(on="recording.finished", when={"tags": {"measurement": "ground_state"}})
async def ground_state_analysis(lab, event: dict | None = None, path: str = "", device: str = "scope", channel: int = 0, window_khz: float = 2):
    import faulthandler, sys
    faulthandler.dump_traceback_later(20, file=sys.stderr)  # where it hangs, if it does (into the run's log)
    lab.set_status("loading the recording")
    rec = load_recording((event or {}).get("path") or path)
    peak = rec.tags["expected_peak_khz"] * 1e3
    import time
    lab.set_status("importing numpy")
    started = time.perf_counter()
    import numpy
    lab.set_status(f"numpy {numpy.__version__} imported in {time.perf_counter() - started:.1f} s; averaging the spectrum")
    frequencies, psd = rec.spectrum(device, channel, f_min=peak - window_khz * 1e3, f_max=peak + window_khz * 1e3)
    lab.set_status("reporting")
    power = float(psd.sum() * (frequencies[1] - frequencies[0]))   # V^2 in the window around the peak
    lab.report(f"peak power {power:.4f} V^2 around {peak / 1e3:g} kHz")
    return {"power": power, "rate": rec.sample_rate(device)}
'''


def test_a_tagged_measurement_is_analysed_from_its_spectrum(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "procedures").mkdir(parents=True)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"scope": {"driver": "simulated_oscilloscope", "config": {"active_channels": 1}}}}))
    (workspace / "procedures" / "ground_state_analysis.py").write_text(ANALYSIS)
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.scope.wait_for(lambda s: s["is_running"], 60)
            for name, tags in (("background", {"measurement": "background", "expected_peak_khz": 100}), ("gs 100 kHz", {"measurement": "ground_state", "expected_peak_khz": 100})):
                with lab.recording(name, tags):
                    time.sleep(0.25)
            try:
                wait_for(lambda: [r for r in lab.list_runs() if r["procedure"] == "ground_state_analysis" and r["status"] not in ("preparing", "starting", "running")] or None, 300, "the analysis")
            except AssertionError as e:  # say what the server did (a timeout alone does not tell a run that never started from one that never ended)
                tail = (workspace / f"server-{url.rsplit(':', 1)[1]}.log").read_text(errors="replace")[-4000:]
                runs = lab.list_runs()
                run_logs = [f"{x['level']} {x['logger']}: {x['message']}" for r in runs for x in lab.get_logs(source=f"run:{r['id']}")]
                raise AssertionError(f"{e}; runs: {runs}; the runs' own log: {run_logs}; server log: {tail}") from None
            time.sleep(1)
            runs = [r for r in lab.list_runs() if r["procedure"] == "ground_state_analysis"]
            assert len(runs) == 1, "the background recording starts nothing"
            run = runs[0]
            assert run["status"] == "finished", run.get("error")
            assert run["result"]["rate"] == 2e6
            assert abs(run["result"]["power"] - 0.05) < 0.005, run["result"]  # a 0 dBm tone into 50 ohm: (0.316 V)^2 / 2
            assert run["reports"][0]["text"].startswith("peak power 0.05")
    finally:
        stop_server(process, log, workspace, url)
