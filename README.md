# Cockpit GPU Metrics

Cockpit GPU Metrics adds a **GPU Metrics** page under **System**. It shows live utilization, VRAM and clock information where available, PCP history, and processes with GPU devices open. History is collected while the browser is closed.

This preview targets Ubuntu 26.04 on amd64 with Cockpit 360 or later and PCP. The collector discovers PCI GPUs using the Intel `i915` and AMD `amdgpu` kernel drivers. NVIDIA, Intel Xe, and the legacy `radeon` driver are outside this release's support.

## Build and install

On an amd64 Ubuntu system with `dpkg-deb`:

```sh
./packaging/build-deb
sudo apt install ./dist/cockpit-gpu_0.1.0~preview2-1_amd64.deb
```

Sign out of Cockpit and sign in again, then select **System → GPU Metrics**. The app records every 10 seconds, starting at installation. Use the history selector to choose a range between 5 minutes and 24 hours. Click a chart or use the history slider to inspect an individual reading.

## Collection and permissions

The collector reads i915 engine counters through the kernel PMU. Radeon boards use the driver’s sysfs counters where available. The optional `radeontop` package supplies a fallback on older Radeon boards with an unambiguous PCI bus. Suspended Radeon devices are skipped and display as unavailable. Restart `cockpit-gpu.service` after changing the GPU inventory.

Device metrics are published in PCP as `mmv.cockpit_gpu.*`, with the PCI address as the instance. The package adds a dedicated PCP archive under `/var/log/pcp/pmlogger/cockpit-gpu`. PCP applies the host’s normal archive rotation and retention policy. The existing CPU and system history keeps its own logger.

The process list uses DRM file descriptors and `fdinfo`. An open device indicates a client. Per-process activity appears when the driver exposes engine time and an increase can be measured across samples. Ubuntu users in the `adm` group can see host-wide process names, users, and PIDs. The metrics, chart history, and device names are readable independently of the process list. Process information is kept in a current snapshot under `/run`.

## Verify and remove

```sh
systemctl status cockpit-gpu.service cockpit-gpu-archive.service
pminfo -f mmv.cockpit_gpu.device_count mmv.cockpit_gpu.busy
cockpit-bridge --packages
sudo apt remove cockpit-gpu
```

Removal stops the collector and archive writer. PCP archives remain on disk. The package has its own Cockpit navigation entry and archive, so it can be tested alongside earlier host-local GPU dashboards.

## Development and releases

Run the hardware and PCP smoke tests on the target machine with `python3 tests/smoke.py`. Run `node tests/history.cjs` to check per-device history and time-range handling. Build the release artifact with `./packaging/build-deb`. The package includes AppStream add-on metadata for repositories that publish an application catalog. [Cockpit application packaging](https://cockpit-project.org/blog/making-a-cockpit-application.html)

For public distribution, add the project homepage to the AppStream metadata once the repository has a public URL and set the Debian maintainer contact in `packaging/control`.

Code is MIT licensed. The AppStream metadata is CC0-1.0.
