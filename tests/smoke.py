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
from pcp import pmapi, pmi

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
            [str(Path(pmapi.pmContext.pmGetConfig("PCP_PMDASADM_DIR")) / "mmv/mmvdump"), str(scratch / "mmv/cockpit_gpu")], text=True,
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
        log.pmiWrite(stamp, 0)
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
    for architecture, syscall in (("x86_64", 298), ("aarch64", 241), ("riscv64", 241)):
        libc = Mock()
        libc.syscall.return_value = 9
        with patch.object(collect.ctypes, "CDLL", return_value=libc), \
             patch.object(collect.os, "uname", return_value=Mock(machine=architecture)):
            counters = collect.IntelCounters(device, None, pmu_root=scratch)
        assert counters.fds == {"rcs0": 9}, counters.fds
        assert libc.syscall.call_args.args[0] == syscall
        assert libc.syscall.call_args.args[3] == 2
    with patch.object(collect.ctypes, "CDLL") as load, \
         patch.object(collect.os, "uname", return_value=Mock(machine="unknown")):
        assert collect.IntelCounters(device, None, pmu_root=scratch).fds == {}
        load.assert_not_called()
    print("Discrete i915 PMU addressing and architecture-specific syscall selection passed.")


def check_nvidia(scratch):
    pci = scratch / "pci/0000:03:00.0"
    pci.mkdir(parents=True)
    driver = scratch / "drivers/nvidia"
    driver.mkdir(parents=True)
    (pci / "driver").symlink_to(driver)
    (pci / "class").write_text("0x030200")
    with patch.object(collect, "product_info", return_value=("GeForce", "NVIDIA GeForce")):
        found = collect.discover(scratch / "drm", pci.parent)
    assert found == [collect.GPU(pci.name, pci, "nvidia", "GeForce", "NVIDIA GeForce", ())]

    gpu_rows = [
        ["00000000:03:00.0", "GPU-one", "25", "128", "2048", "N/A"],
        ["00000001:04:00.0", "GPU-two", "12", "N/A", "8192", "1020"],
        ["00000000:09:00.0", "GPU-other", "99", "19", "1024", "400"],
    ]
    process_rows = [["GPU-one", "31"], ["GPU-two", "31"], ["GPU-one", "31"], ["GPU-other", "51"]]
    with patch.object(collect, "nvidia_query", side_effect=[gpu_rows, process_rows]):
        readings, processes = collect.nvidia_sample({pci.name, "0001:04:00.0"})
    assert readings == {
        pci.name: {"busy": 25, "vram.used": 128 * 1024**2, "vram.total": 2048 * 1024**2, "clock": -1},
        "0001:04:00.0": {"busy": 12, "vram.used": -1, "vram.total": 8192 * 1024**2, "clock": 1020},
    }
    assert processes == {31: {pci.name, "0001:04:00.0"}}
    proc = scratch / "proc/31"
    proc.mkdir(parents=True)
    (proc / "comm").write_text("compute-worker")
    (proc / "stat").write_text("31 (compute-worker) " + " ".join(["S"] + ["0"] * 19))
    with patch.object(collect, "process_service", return_value=None):
        rows, _ = collect.clients({}, {}, proc=proc.parent, reported=processes)
    assert {row["gpu"] for row in rows} == processes[31]
    assert all(row["name"] == "compute-worker" and row["active"] is None for row in rows)
    print("Headless NVIDIA discovery, metric parsing, and compute client mapping passed.")


def main():
    check_labels()
    devices = check_discovery()
    with tempfile.TemporaryDirectory() as scratch:
        check_discrete_intel_pmu(Path(scratch))
        check_nvidia(Path(scratch))
        check_mmv(Path(scratch), devices)
        check_archive(Path(scratch))


if __name__ == "__main__":
    main()
