#!/usr/bin/python3
"""Publish per-GPU PCP metrics and current DRM clients."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
import ctypes
from dataclasses import dataclass
import grp
import json
import math
import os
from pathlib import Path
import pwd
import re
import stat
import struct
import subprocess
import time

import cmmv
from pcp import mmv, pmapi


INTERVAL = 10
RUNTIME = Path("/run/cockpit-gpu")
DRM = Path("/sys/class/drm")
PCI_DEVICES = Path("/sys/bus/pci/devices")
PMU = Path("/sys/bus/event_source/devices")
PERF_EVENT_OPEN = {"x86_64": 298, "aarch64": 241, "riscv64": 241}
PCI_ADDRESS = re.compile(r"([0-9a-f]{4}):([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])")
DRIVERS = {"i915", "amdgpu", "nvidia"}
ENGINES = ("rcs0", "vcs0", "bcs0", "vecs0")
METRICS = (
    "render", "video", "copy", "enhance",
    "busy", "vram.used", "vram.total", "clock",
)
UNAVAILABLE = -1


@dataclass(frozen=True)
class GPU:
    address: str
    pci: Path
    driver: str
    name: str | None
    label: str | None
    nodes: tuple

    @property
    def instance(self):
        domain, bus, device, function = (int(part, 16) for part in PCI_ADDRESS.fullmatch(self.address).groups())
        return ctypes.c_int32(domain << 16 | bus << 8 | device << 3 | function).value


def compact_label(model, vendor):
    if not model:
        return None
    variant = re.search(r"\[([^\[\]]+)\]$", model)
    label = variant[1] if variant else model
    label = label.split(" / ", 1)[0].strip()
    label = re.sub(r"\s+(?:Integrated Graphics Controller|Graphics Controller)$", "", label, flags=re.I)

    abbreviation = re.search(r"\[([^\[\]]+)\]$", vendor)
    brand = abbreviation[1].split("/", 1)[0] if abbreviation else re.sub(
        r"(?:,?\s+(?:Inc\.?|Corporation|Corp\.?|Ltd\.?|Limited))+$", "", vendor, flags=re.I,
    )
    brand = brand.strip()
    if brand and not re.match(re.escape(brand) + r"\b", label, re.I):
        label = f"{brand} {label}"
    return label


def product_info(address):
    try:
        result = subprocess.run(
            ["/usr/bin/lspci", "-D", "-vmm", "-s", address],
            check=True, capture_output=True, text=True, timeout=2,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None

    fields = dict(line.split(":\t", 1) for line in result.stdout.splitlines() if ":\t" in line)
    model = fields.get("Device", "").strip() or None
    return model, compact_label(model, fields.get("Vendor", ""))


def discover(drm=DRM, pci_devices=PCI_DEVICES):
    devices = {}
    for card in sorted(drm.glob("card[0-9]*")):
        if not re.fullmatch(r"card\d+", card.name):
            continue
        try:
            pci = (card / "device").resolve(strict=True)
            driver = (pci / "driver").resolve(strict=True).name
            if driver not in DRIVERS or not PCI_ADDRESS.fullmatch(pci.name):
                continue
            nodes = []
            for node in (pci / "drm").iterdir():
                if re.fullmatch(r"card\d+|renderD\d+", node.name):
                    try:
                        major, minor = (int(value) for value in (node / "dev").read_text().strip().split(":"))
                        nodes.append(os.makedev(major, minor))
                    except (OSError, ValueError):
                        continue
        except OSError:
            continue
        name, label = product_info(pci.name)
        devices[pci.name] = GPU(pci.name, pci, driver, name, label, tuple(nodes))
    # Headless NVIDIA drivers can expose GPUs without registering DRM cards.
    for pci in sorted(pci_devices.glob("*")):
        if pci.name in devices or not PCI_ADDRESS.fullmatch(pci.name):
            continue
        try:
            if (pci / "driver").resolve(strict=True).name != "nvidia":
                continue
            if not (pci / "class").read_text().startswith(("0x03", "0x12")):
                continue
        except OSError:
            continue
        name, label = product_info(pci.name)
        devices[pci.name] = GPU(pci.name, pci, "nvidia", name, label, ())
    return list(devices.values())


class IntelCounters:
    """Sample the i915 engine PMU on supported Linux architectures."""

    def __init__(self, device, integrated, pmu_root=PMU):
        self.fds = {}
        self.previous = {}
        self.timestamp = None
        pmu = pmu_root / ("i915_" + device.address.replace(":", "_"))
        if not pmu.exists() and device.address == integrated:
            pmu = pmu_root / "i915"
        try:
            pmu_type = int((pmu / "type").read_text())
            cpu = int(re.split(r"[,\-]", (pmu / "cpumask").read_text().strip(), maxsplit=1)[0])
        except (OSError, ValueError):
            return
        machine = os.uname().machine
        syscall_number = PERF_EVENT_OPEN.get(machine)
        if syscall_number is None:
            print(f"{device.address} i915 engine counters are unavailable on {machine}", flush=True)
            return
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.argtypes = [ctypes.c_long]
        libc.syscall.restype = ctypes.c_long
        for engine in ENGINES:
            try:
                event = (pmu / "events" / f"{engine}-busy").read_text().strip()
                config = int(event.removeprefix("config="), 0)
                # perf_event_attr v0 and PERF_FLAG_FD_CLOEXEC.
                attr = ctypes.create_string_buffer(64)
                struct.pack_into("=IIQ", attr, 0, pmu_type, len(attr), config)
                fd = libc.syscall(syscall_number, ctypes.byref(attr), -1, cpu, -1, 8)
                if fd < 0:
                    raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
                self.fds[engine] = fd
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                print(f"{device.address} i915 {engine}: {error}", flush=True)

    def sample(self):
        now = time.monotonic_ns()
        current = {}
        for engine, fd in self.fds.items():
            try:
                current[engine] = struct.unpack("=Q", os.read(fd, 8))[0]
            except (OSError, struct.error):
                continue
        values = {}
        for name, engine in zip(METRICS, ENGINES):
            busy = current.get(engine)
            previous = self.previous.get(engine)
            if busy is not None and previous is not None and busy >= previous:
                values[name] = min(100, 100 * (busy - previous) / (now - self.timestamp))
        self.timestamp, self.previous = now, current
        return values


def read_number(path):
    try:
        return int(path.read_text())
    except (OSError, ValueError):
        return UNAVAILABLE


def amd_sample(device, use_radeontop):
    pci = device.pci
    try:
        power = (pci / "power/runtime_status").read_text().strip()
        if power in ("suspended", "suspending", "resuming"):
            return {}
    except OSError:
        pass
    busy = read_number(pci / "gpu_busy_percent")
    clock = UNAVAILABLE
    try:
        current = re.search(r"(\d+)\s*MHz\s*\*", (pci / "pp_dpm_sclk").read_text(), re.I)
        if current:
            clock = int(current[1])
    except OSError:
        pass
    if busy == UNAVAILABLE and use_radeontop:
        bus = device.address[5:7]
        try:
            result = subprocess.run(
                ["/usr/bin/radeontop", "-b", bus, "-d", "-", "-i", "1", "-t", "20", "-l", "1"],
                env={"LC_ALL": "C"}, check=True, capture_output=True, text=True, timeout=3,
            )
            load = re.search(r": bus " + bus + r", gpu (\d+(?:\.\d+)?)%", result.stdout, re.I)
            frequency = re.search(r", sclk [\d.]+% (\d+(?:\.\d+)?)ghz", result.stdout)
            if load:
                busy = float(load[1])
            if frequency:
                clock = round(float(frequency[1]) * 1000)
        except (OSError, subprocess.SubprocessError):
            pass
    return {
        "busy": busy, "vram.used": read_number(pci / "mem_info_vram_used"),
        "vram.total": read_number(pci / "mem_info_vram_total"), "clock": clock,
    }


def nvidia_query(option):
    try:
        result = subprocess.run(
            ["/usr/bin/nvidia-smi", option, "--format=csv,noheader,nounits"],
            env={"LC_ALL": "C"}, check=True, capture_output=True, text=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    return csv.reader(result.stdout.splitlines(), skipinitialspace=True)


def nvidia_value(raw, scale=1):
    try:
        return int(raw) * scale
    except ValueError:
        return UNAVAILABLE


def nvidia_sample(addresses):
    readings = {}
    by_uuid = {}
    for row in nvidia_query("--query-gpu=pci.bus_id,uuid,utilization.gpu,memory.used,memory.total,clocks.current.graphics"):
        if len(row) != 6:
            continue
        bus, uuid, busy, used, total, clock = row
        # nvidia-smi pads its PCI domains to eight hexadecimal digits.
        address = bus.strip().lower()
        if len(address) == 16:
            address = address.removeprefix("0000")
        if address not in addresses:
            continue
        by_uuid[uuid.strip()] = address
        readings[address] = {
            "busy": nvidia_value(busy),
            "vram.used": nvidia_value(used, 1024 ** 2),
            "vram.total": nvidia_value(total, 1024 ** 2),
            "clock": nvidia_value(clock),
        }
    processes = defaultdict(set)
    if by_uuid:
        for row in nvidia_query("--query-compute-apps=gpu_uuid,pid"):
            if len(row) == 2 and row[0].strip() in by_uuid and row[1].strip().isdecimal():
                processes[int(row[1])].add(by_uuid[row[0].strip()])
    return readings, processes


# Use libsystemd to resolve cgroup membership, including escaped unit names.
SYSTEMD = ctypes.CDLL("libsystemd.so.0")
LIBC = ctypes.CDLL(None)
LIBC.free.argtypes = [ctypes.c_void_p]
LIBC.free.restype = None
for systemd_lookup in (SYSTEMD.sd_pid_get_unit, SYSTEMD.sd_pid_get_user_unit):
    systemd_lookup.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_char_p)]
    systemd_lookup.restype = ctypes.c_int
SYSTEMD.sd_pid_get_owner_uid.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
SYSTEMD.sd_pid_get_owner_uid.restype = ctypes.c_int


def read_unit(lookup, pid):
    result = ctypes.c_char_p()
    if lookup(pid, ctypes.byref(result)) < 0 or not result:
        return None
    try:
        return result.value.decode("utf-8", errors="replace")
    finally:
        LIBC.free(result)


def process_service(pid):
    unit = read_unit(SYSTEMD.sd_pid_get_user_unit, pid)
    if unit:
        owner = ctypes.c_uint()
        if unit.endswith(".service") and SYSTEMD.sd_pid_get_owner_uid(pid, ctypes.byref(owner)) >= 0:
            return {"unit": unit, "owner": owner.value}
        return None

    unit = read_unit(SYSTEMD.sd_pid_get_unit, pid)
    if unit and unit.endswith(".service") and not re.fullmatch(r"user@\d+\.service", unit):
        return {"unit": unit, "owner": None}
    return None


def clients(nodes, previous, proc=Path("/proc"), reported=None):
    reported = reported or {}
    current = {}
    rows = []
    for process in proc.iterdir():
        if not process.name.isdecimal():
            continue
        pid = int(process.name)
        usage = {gpu: {} for gpu in reported.get(pid, ())}
        try:
            descriptors = list((process / "fd").iterdir()) if nodes else ()
        except OSError:
            descriptors = ()
        try:
            for fd in descriptors:
                try:
                    target = fd.stat()
                    gpu = nodes.get(target.st_rdev) if stat.S_ISCHR(target.st_mode) else None
                    if gpu is None:
                        continue
                    engines = usage.setdefault(gpu, {})
                    info = (process / "fdinfo" / fd.name).read_text()
                    client = re.search(r"^drm-client-id:\s+(\d+)", info, re.M)
                    if client:
                        for name, ns in re.findall(r"^drm-engine-([\w-]+):\s+(\d+) ns", info, re.M):
                            engines[(client[1], name)] = int(ns)
                except OSError:
                    continue
            if not usage:
                continue
            name = (process / "comm").read_text(errors="replace").strip()
            start = (process / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()[19]
            uid = process.stat().st_uid
        except (OSError, IndexError):
            continue
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = str(uid)
        service = process_service(pid)
        for gpu, engines in usage.items():
            key = (process.name, start, gpu)
            old = previous.get(key, {})
            deltas = [value - old[engine] for engine, value in engines.items()
                      if engine in old and value >= old[engine]]
            active = any(deltas) if deltas else None
            rows.append({"gpu": gpu, "pid": pid, "user": user,
                         "name": name, "active": active, "service": service})
            current[key] = engines
    return sorted(rows, key=lambda row: (row["active"] is not True, row["pid"])), current


def snapshot(path, content, mode, gid=-1):
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as output:
        os.fchmod(output.fileno(), 0o600)
        json.dump(content, output)
        if gid != -1:
            os.fchown(output.fileno(), -1, gid)
        os.fchmod(output.fileno(), mode)
    temporary.replace(path)


def publish(devices):
    domain = mmv.mmv_indom(1, "GPU PCI addresses")
    domain.set_instances([mmv.mmv_instance(device.instance, device.address) for device in devices])
    values = mmv.MemoryMappedValues("cockpit_gpu", cluster=0, flags=cmmv.MMV_FLAG_PROCESS)
    values.add_indom(domain)
    values.add_metrics([
        mmv.mmv_metric(name, item, cmmv.MMV_TYPE_DOUBLE, cmmv.MMV_SEM_INSTANT,
                       pmapi.pmUnits(), indom=1, shorttext=name)
        for item, name in enumerate(METRICS, start=1)
    ])
    values.add_metric(mmv.mmv_metric("device_count", 0, cmmv.MMV_TYPE_U32, cmmv.MMV_SEM_INSTANT,
                                     pmapi.pmUnits(), shorttext="Detected GPUs"))
    values.start()
    if not values.started():
        directory = Path(pmapi.pmContext.pmGetConfig("PCP_TMP_DIR")) / "mmv"
        raise RuntimeError(f"Could not create the GPU MMV file in {directory}")
    count = values.lookup_mapping("device_count", None)
    mappings = {
        device.address: {name: values.lookup_mapping(name, device.address) for name in METRICS}
        for device in devices
    }
    if not count or any(not all(mapping.values()) for mapping in mappings.values()):
        raise RuntimeError("Unable to initialize the PCP MMV metrics")
    for mapping in mappings.values():
        for address in mapping.values():
            values.set(address, UNAVAILABLE)
    values.set(count, len(devices))
    return values, mappings


def main(runtime=RUNTIME):
    devices = discover()
    snapshot(runtime / "devices.json",
             {device.address: {"name": device.name, "label": device.label, "driver": device.driver} for device in devices}, 0o644)
    values, mappings = publish(devices)
    integrated = next((device.address for device in devices if device.driver == "i915"
                       and device.address[5:7] == "00"), None)
    intel = {device.address: IntelCounters(device, integrated) for device in devices if device.driver == "i915"}
    amd_buses = Counter(device.address[5:7] for device in devices if device.driver == "amdgpu")
    nvidia_addresses = {device.address for device in devices if device.driver == "nvidia"}
    nodes = {node: device.address for device in devices for node in device.nodes}
    try:
        admin_group = grp.getgrnam("adm").gr_gid
    except KeyError:
        admin_group = 0
    previous = {}
    try:
        while True:
            started = time.monotonic()
            nvidia, reported = nvidia_sample(nvidia_addresses) if nvidia_addresses else ({}, {})
            for device in devices:
                if device.driver == "i915":
                    reading = intel[device.address].sample()
                elif device.driver == "nvidia":
                    reading = nvidia.get(device.address, {})
                else:
                    bus = device.address[5:7]
                    reading = amd_sample(device, device.address.startswith("0000:") and bus != "00" and amd_buses[bus] == 1)
                for name, address in mappings[device.address].items():
                    number = reading.get(name, UNAVAILABLE)
                    values.set(address, number if math.isfinite(number) else UNAVAILABLE)
            rows, previous = clients(nodes, previous, reported=reported) if nodes or reported else ([], {})
            snapshot(runtime / "clients.json", {"at": time.time(), "clients": rows}, 0o640, admin_group)
            time.sleep(max(0, started + INTERVAL - time.monotonic()))
    finally:
        values.stop()


if __name__ == "__main__":
    main()
