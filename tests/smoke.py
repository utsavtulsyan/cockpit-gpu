#!/usr/bin/python3
"""Check discovery, MMV mappings, and Cockpit archive replay on a target host."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import Mock, patch

import cpmapi
from pcp import pmi

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collector"))
import collect


def check_discovery():
    devices = collect.discover()
    assert len({device.instance for device in devices}) == len(devices)
    nodes = {node: device.address for device in devices for node in device.nodes}
    expected = set()
    with ExitStack() as stack:
        for path in Path("/dev/dri").glob("renderD*"):
            if not path.exists() or path.stat().st_rdev not in nodes:
                continue
            try:
                fd = os.open(path, os.O_RDWR)
            except PermissionError:
                continue
            stack.callback(os.close, fd)
            expected.add(nodes[path.stat().st_rdev])
        rows, _ = collect.clients(nodes, {})
        found = {row["gpu"] for row in rows if row["pid"] == os.getpid()}
        assert expected == found, (expected, found)
    print(f"DRM discovery found {len(devices)} supported GPUs and identified {len(expected)} open render devices.")
    return devices


def check_mmv(scratch, devices):
    os.environ["PCP_TMP_DIR"] = str(scratch)
    (scratch / "mmv").mkdir()
    values, mappings = collect.publish(devices)
    try:
        dump = subprocess.check_output(
            ["/usr/lib/pcp/pmdas/mmv/mmvdump", str(scratch / "mmv/cockpit_gpu")], text=True,
        )
        for device in devices:
            assert mappings[device.address], device.address
            assert device.address in dump, device.address
        for name in collect.METRICS:
            assert name in dump, name
        print("PCP MMV contains the metric inventory and per-PCI instance mappings.")
    finally:
        values.stop()


def check_archive(scratch):
    addresses = ("0000:00:02.0", "0000:03:00.0")
    metrics = ["mmv.cockpit_gpu." + metric for metric in collect.METRICS]
    log = pmi.pmiLogImport(str(scratch / "metrics"))
    domain = log.pmiInDom(70, 1)
    for index, address in enumerate(addresses):
        log.pmiAddInstance(domain, address, index)
    for index, metric in enumerate(metrics, 1):
        log.pmiAddMetric(metric, log.pmiID(70, 90, index), cpmapi.PM_TYPE_DOUBLE,
                         domain, cpmapi.PM_SEM_INSTANT, log.pmiUnits(0, 0, 0, 0, 0, 0))
    now = int(time.time())
    for index, stamp in enumerate((now - 20, now - 10)):
        for metric in metrics:
            for gpu, address in enumerate(addresses):
                log.pmiPutValue(metric, address, str(index + 10 * (gpu + 1)))
        log.pmiWrite(stamp)
    log.pmiEnd()

    with subprocess.Popen(["timeout", "10", "cockpit-bridge"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as bridge:
        def send(options):
            message = b"\n" + json.dumps(options).encode()
            bridge.stdin.write(str(len(message)).encode() + b"\n" + message)
            bridge.stdin.flush()

        try:
            send({"command": "init", "version": 1, "host": "localhost"})
            send({"command": "open", "channel": "gpu", "payload": "metrics1", "source": str(scratch),
                  "interval": 10000, "timestamp": (now - 20) * 1000, "limit": 2,
                  "metrics": [{"name": metric} for metric in metrics]})
            replay = []
            labels = []
            while size := bridge.stdout.readline():
                channel, payload = bridge.stdout.read(int(size)).decode().split("\n", 1)
                data = json.loads(payload)
                if channel == "gpu":
                    if isinstance(data, list):
                        replay.extend(data)
                    else:
                        labels = [tuple(metric["instances"]) for metric in data["metrics"]]
                elif data.get("command") == "close":
                    assert not data.get("problem"), data
                    break
            assert all(label == addresses for label in labels) and len(labels) == len(metrics), labels
            assert replay == [[[10, 20]] * len(metrics), [[11, 21]] * len(metrics)], replay
        finally:
            bridge.terminate()
    print("Cockpit replayed two 10-second PCP samples with distinct values for both GPUs.")


def check_labels():
    assert collect.compact_label("Sun LE [Radeon HD 8550M / R5 M230]", "Advanced Micro Devices, Inc. [AMD/ATI]") == "AMD Radeon HD 8550M"
    assert collect.compact_label("Haswell-ULT Integrated Graphics Controller", "Intel Corporation") == "Intel Haswell-ULT"
    assert collect.compact_label("Iris Xe Graphics", "") == "Iris Xe Graphics"
    assert collect.compact_label(None, "Intel Corporation") is None


def check_discrete_intel_pmu(scratch):
    pmu = scratch / "i915_0000_03_00.0"
    (pmu / "events").mkdir(parents=True)
    (pmu / "type").write_text("15")
    (pmu / "cpumask").write_text("2")
    (pmu / "events/rcs0-busy").write_text("config=0x1")
    device = collect.GPU("0000:03:00.0", scratch, "i915", None, None, ())
    libc = Mock()
    libc.syscall.return_value = 9
    with patch.object(collect.ctypes, "CDLL", return_value=libc):
        counters = collect.IntelCounters(device, None, pmu_root=scratch)
    assert counters.fds == {"rcs0": 9}, counters.fds
    assert libc.syscall.call_args.args[3] == 2
    print("Discrete i915 PMU lookup preserves the PCI function separator.")


def main():
    check_labels()
    devices = check_discovery()
    with tempfile.TemporaryDirectory() as scratch:
        check_discrete_intel_pmu(Path(scratch))
        check_mmv(Path(scratch), devices)
        check_archive(Path(scratch))


if __name__ == "__main__":
    main()
