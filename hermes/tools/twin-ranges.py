"""twin-ranges.py: the nominal ranges of the Essen factory twin's metrics, from its source, as JSON.

  python3 -I hermes/tools/twin-ranges.py ~/essen-demo/unreal/PCB_Essen/Plugins/FactoryTwin/Source/FactorySim \
      > site/essen-smt/ranges.json

The twin defines each station type (archetype) and its metrics in C++ (FactorySeedCommandlet.cpp for the SMT
types, FactorySeedAssemblyCommandlet.cpp for final assembly) and the stations of the Essen lines in
FactorySeedPlantCommandlet.cpp (the Template table: device -> archetype). This script reads those three files
and writes, per metric and per device: unit, nominal range, absolute range, the value the twin shows in a fault.
The operator reads it (pilot-alarms: the alarm prompt and plant_state), so it does not call a value normal
that is outside the band (2026-12-16: it called 283 °C on the reflow oven normal; the band is 235-248 °C).
Standard library only. Rerun when the twin's seed commandlets change.
"""
import json
import re
import sys
from pathlib import Path

NUM = r"(-?[\d.]+)"
RANGE = r"\{\s*" + NUM + r"\s*,\s*" + NUM + r"\s*\}"
# MakeFloat(Metric)(TEXT("name"), TEXT("unit"), {nom}, {abs}, idle, fault)
FLOAT = re.compile(r"MakeFloat(?:Metric)?\(\s*TEXT\(\"(\w+)\"\)\s*,\s*TEXT\(\"([^\"]*)\"\)\s*,\s*" + RANGE
                   + r"\s*,\s*" + RANGE + r"\s*,\s*" + NUM + r"\s*,\s*" + NUM + r"\s*\)")
# MakeInt(Metric)(TEXT("name"), TEXT("unit"), {nom}, {abs}, idle)
INT = re.compile(r"MakeInt(?:Metric)?\(\s*TEXT\(\"(\w+)\"\)\s*,\s*TEXT\(\"([^\"]*)\"\)\s*,\s*" + RANGE
                 + r"\s*,\s*" + RANGE + r"\s*,\s*" + NUM + r"\s*\)")
# MakeCycleTime(Metric)(TEXT("name"), {nom}, {abs})
CYCLE = re.compile(r"MakeCycleTime(?:Metric)?\(\s*TEXT\(\"(\w+)\"\)\s*,\s*" + RANGE + r"\s*,\s*" + RANGE + r"\s*\)")
ARCH = re.compile(r"CreateAsset<UFactoryMachineArchetype>\(\s*ArchetypeFolder\s*,\s*TEXT\(\"(A_\w+)\"\)")
DESC = re.compile(r"NSLOCTEXT\(\"FactoryTwin\",\s*\"\w+\",\s*((?:\"(?:[^\"\\]|\\.)*\"\s*)+)\)")
TEMPLATE = re.compile(r"\{\s*TEXT\(\"([A-Z_]+)\"\)\s*,\s*TEXT\(\"(A_\w+)\"\)")
INSPECT = re.compile(r"bIsInspectionStation\s*=\s*true")
FAILRATE = re.compile(r"DefaultFailRate\s*=\s*([\d.]+)f?")

STATE_CODES = {0: "Idle", 1: "Running", 2: "Fault", 3: "Blocked", 4: "Warmup", 5: "Cooldown"}   # FactorySimTypes.h


def f(v):
    x = float(v)
    return int(x) if x.is_integer() else x


def archetypes(text: str) -> dict:
    out = {}
    starts = [(m.start(), m.group(1)) for m in ARCH.finditer(text)]
    for i, (pos, name) in enumerate(starts):
        block = text[pos: starts[i + 1][0] if i + 1 < len(starts) else len(text)]
        block = block.split("// Instances")[0] if "// Instances" in block else block
        metrics = {}
        for m in FLOAT.finditer(block):
            metrics[m[1]] = {"unit": m[2], "nominal": [f(m[3]), f(m[4])], "absolute": [f(m[5]), f(m[6])],
                             "idle_value": f(m[7]), "fault_value": f(m[8])}
        for m in INT.finditer(block):
            metrics[m[1]] = {"unit": m[2], "nominal": [f(m[3]), f(m[4])], "absolute": [f(m[5]), f(m[6])],
                             "idle_value": f(m[7])}
        for m in CYCLE.finditer(block):
            metrics[m[1]] = {"unit": "s", "nominal": [f(m[2]), f(m[3])], "absolute": [f(m[4]), f(m[5])],
                             "note": "published when a cycle ends"}
        d = DESC.search(block)
        desc = "".join(re.findall(r"\"((?:[^\"\\]|\\.)*)\"", d[1])) if d else ""
        fr = FAILRATE.search(block)
        out[name] = {"description": desc, "inspection_station": bool(INSPECT.search(block)),
                     "fail_rate": float(fr[1]) if fr else None, "metrics": metrics}
    return out


def main(src: Path) -> dict:
    priv = src / "Private"
    types = {}
    for name in ("FactorySeedCommandlet.cpp", "FactorySeedAssemblyCommandlet.cpp"):
        types.update(archetypes((priv / name).read_text()))
    plant = (priv / "FactorySeedPlantCommandlet.cpp").read_text()
    table = dict(TEMPLATE.findall(plant))
    # One per line, outside the Template table (FactorySeedPlantCommandlet.cpp: ConveyorDevice, ControllerDevice).
    table.setdefault("Conveyor", "A_Conveyor")
    table.setdefault("LINE_CONTROLLER", "A_Controller")
    devices = {}
    for dev, arch in table.items():
        t = types.get(arch)
        if t is None:
            continue
        devices[dev] = {"archetype": arch, "inspection_station": t["inspection_station"],
                        "fail_rate": t["fail_rate"], "metrics": t["metrics"]}
    return {
        "_source": "hermes/tools/twin-ranges.py from the twin's seed commandlets "
                   "(unreal/PCB_Essen/Plugins/FactoryTwin/Source/FactorySim/Private); rerun, do not edit",
        "site": "Essen SMT (InnoLab_Essen_SMT, Line1..Line3)",
        "meaning": {"nominal": "the band the value stays in while the station runs normally",
                    "absolute": "the physical limits of the reading",
                    "fault_value": "the value the twin drives the metric to when the station is in a fault",
                    "state_code": STATE_CODES,
                    "synthetic": "state_code, part_id, current_part_id, event_type, ready, busy, station_enabled, "
                                 "control_mode, inspection_result, fail_counter: every station; no range"},
        "devices": dict(sorted(devices.items())),
        "archetypes": {k: {"description": v["description"], "metrics": v["metrics"]} for k, v in sorted(types.items())},
    }


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1]).expanduser()), indent=1, ensure_ascii=False))
