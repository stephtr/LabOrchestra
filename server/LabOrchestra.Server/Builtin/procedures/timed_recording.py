"""Ships with LabOrchestra. A procedure of the same name in the workspace's procedures/ replaces it."""

import time

from laborchestra import procedure


@procedure(title="Timed recording", devices=[])
async def timed_recording(lab, duration_s: float, name: str = ""):
    """Records for a set time, then stops.

    Stopping the recording by hand ends it early. Pausing the run stops the clock, while the recording goes on.

    Args:
        duration_s: how long to record, in seconds
        name: the file name; may stay empty while recordings are numbered
    """
    if duration_s <= 0:
        raise ValueError("duration_s must be longer than 0")
    if not name.strip() and not (await lab.raw.get_recording()).get("numbering"):
        name = time.strftime("recording_%Y-%m-%d_%H-%M-%S")  # without numbers a recording needs a name of its own
    async with lab.recording(name):
        started = (await lab.raw.get_recording()).get("start_time")
        seconds = max(1, round(duration_s))
        step = duration_s / seconds
        for _ in lab.progress(seconds, "s"):
            await lab.sleep(step)
            current = await lab.raw.get_recording()
            if not current.get("active") or current.get("start_time") != started:
                lab.status("The recording was stopped by hand")
                return {"ended_early": True}
    return {"ended_early": False}
