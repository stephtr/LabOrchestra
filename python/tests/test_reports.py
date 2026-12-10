"""A procedure reports back with lab.report(...): messages and pictures are kept with the run, announced to every client (the popups), and given to MCP."""

import base64
import json
import struct
import zlib

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from test_mcp import call, invoke


def png(width: int = 2, height: int = 2) -> bytes:
    """A tiny real PNG (grey pixels)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


PROCEDURE = '''from laborchestra import procedure

PNG = bytes.fromhex("{png}")


@procedure()
async def evaluate(lab, mistakes: bool = False):
    lab.report("Fit: T1 = 3.20 ms\\n4 peaks")
    lab.report(PNG, title="Overview")
    lab.report(b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4"/></svg>', title="Sketch")
    if mistakes:
        for wrong in (42, b"not a picture", "x" * 20_001):
            try:
                lab.report(wrong)
            except (TypeError, ValueError) as e:
                lab.report(f"refused: {{type(e).__name__}}")
    return "done"
'''


def test_a_procedure_reports_messages_and_pictures(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "procedures").mkdir(parents=True)
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    (workspace / "procedures" / "evaluate.py").write_text(PROCEDURE.format(png=png().hex()))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            announced = []
            lab._async._hub.on("report")(lambda report: announced.append(report))  # what the dashboard's popups get
            run = lab.start_procedure("evaluate", mistakes=True)
            done = lab.wait_for_run(run["id"], 300)
            assert done["status"] == "finished", done
            reports = done["reports"]
            assert [(r["title"], r["text"], r["image"]) for r in reports[:3]] == [
                (None, "Fit: T1 = 3.20 ms\n4 peaks", None), ("Overview", None, "image/png"), ("Sketch", None, "image/svg+xml")]
            assert [r["text"] for r in reports[3:]] == ["refused: TypeError", "refused: ValueError", "refused: ValueError"]  # the procedure is told, at once
            wait_for(lambda: len(announced) == 6, 10, "every report announced")
            assert announced[1]["run"] == run["id"] and announced[1]["procedure"] == "evaluate" and announced[1]["entry"]["image"] == "image/png"
            picture = invoke(lab, "get_report_image", run["id"], 1)
            assert picture["mime"] == "image/png" and bytes(picture["data"]) == png()

            # kept: the run from the history has them too
            assert [r["n"] for r in lab.get_run(run["id"])["reports"]] == list(range(6))

            # MCP: the messages in the run, the PNG as an image (an SVG is not an image to most clients)
            invoke(lab, "set_mcp_mode", "read_only")
            token = invoke(lab, "create_mcp_token", "tester", "read_only")["token"]
            result, text = call(url, token, "get_run", id=run["id"])
            assert "Fit: T1 = 3.20 ms" in text
            images = [c for c in result["content"] if c["type"] == "image"]
            assert len(images) == 1 and images[0]["mimeType"] == "image/png" and base64.b64decode(images[0]["data"]) == png()
    finally:
        stop_server(process, log, workspace, url)
