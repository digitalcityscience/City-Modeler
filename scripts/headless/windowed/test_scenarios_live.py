# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""scripts/perf/scenarios.py in a window: buttons start jobs, the harness waits, pressing during a job is refused."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import HERE, addon, check, main  # noqa: E402

sys.path.insert(0, os.path.join(HERE, "..", "..", "perf"))


def test():
    addon("common.background_job")   # enables the add-on
    import scenarios
    out = os.path.join(tempfile.gettempdir(), "live.json")
    scenarios.start([["open.preview", {"key": "delft"}], ["open.pick_load", {"n": 2, "mode": "HIGHEST"}],
                     ["close.unload_all", {}], ["wrong.press_while_busy", {}], ["open.preview", {"key": "seq"}]], out)
    while scenarios.status()["state"] == "running":
        yield 0.2
    doc = scenarios._RUN.doc
    print(doc.get("harness_error"))
    check("finished", doc["state"] == "finished" and not doc["failures"], [f["signature"] for f in doc["failures"]])
    check("every step ran", len(doc["steps"]) == 6 and all(s["status"] == "ok" for s in doc["steps"]),
          [(s["step"], s["status"], s.get("said") or s.get("error")) for s in doc["steps"]])


main(test)
