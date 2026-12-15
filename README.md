# Cockpit GPU Metrics

Cockpit GPU Metrics adds a **GPU Metrics** page under **System**. It shows live utilization, VRAM and clock information where available, PCP history, and processes with GPU devices open. History is collected while the browser is closed.

The app runs on Linux with systemd, Cockpit, PCP, and Python 3.9 or newer.
The collector supports Intel `i915`, AMD `amdgpu`, and NVIDIA cards that
work with the host driver's `nvidia-smi`. Packages are architecture-independent.
Intel engine counters have syscall support on x86-64, ARM64, and RISC-V 64.
Availability also depends on the hardware and kernel driver.

## Build and install

For Debian and Ubuntu, build with `dpkg-deb` and install the resulting package:

```sh
./packaging/build-deb
sudo apt install ./dist/cockpit-gpu_0.1.0~preview9-1_all.deb
```

For Fedora and compatible RPM-based distributions, build with `rpmbuild` and
enable the services after installing:

```sh
./packaging/build-rpm
sudo dnf install ./dist/cockpit-gpu-0.1.0~preview9-1.noarch.rpm
sudo systemctl enable --now cockpit-gpu.service cockpit-gpu-archive.service
```

Cockpit must be running on the Linux GPU host. A Mac can access it through a
browser or run it in an ARM64 Linux VM. GPU readings inside a VM require a GPU
available to that guest.

Sign out of Cockpit and sign in again, then select **System → GPU Metrics**. The app records every 10 seconds, starting at installation. Use the history selector to choose a range between 5 minutes and 24 hours. Click a chart or use the history slider to inspect an individual reading.

## Collection and permissions

The collector reads i915 engine counters through the kernel PMU. Radeon boards use the driver’s sysfs counters where available. The optional `radeontop` package supplies a fallback on older Radeon boards with an unambiguous PCI bus. Suspended Radeon devices are skipped and display as unavailable. NVIDIA readings use `nvidia-smi` from the installed driver, including utilization, VRAM, and graphics clock where the driver exposes them. NVIDIA compute clients are matched by GPU UUID and PID. Graphics clients are detected when they have DRM nodes open. Restart `cockpit-gpu.service` after changing the GPU inventory.

Device metrics are published in PCP as `mmv.cockpit_gpu.*`, with the PCI address as the instance. The package adds a dedicated PCP archive under `/var/log/pcp/pmlogger/cockpit-gpu`. PCP applies the host’s normal archive rotation and retention policy. The existing CPU and system history keeps its own logger.

The native GPU table uses compact names derived from PCI utilities. Identical names are shown with their PCI addresses, and an address is used when a model name is unavailable. Each GPU detail shows the full device name reported by PCI utilities, with the PCI address and driver below. The native Metrics page plots the highest utilization reported by any GPU at each sample.

The process list uses DRM file descriptors and `fdinfo`. It uses systemd's PID lookup to link system services and the signed-in user's services to Cockpit's service details. An open device indicates a client. Per-process activity appears when the driver exposes engine time and an increase can be measured across samples. Members of the host's `adm` group can see host-wide process names, users, and PIDs. On a system without that group, the process snapshot is restricted to root and members of the root group. The metrics, chart history, and device names are readable independently of the process list. Process information is kept in a current snapshot under `/run`.

## Verify and remove

```sh
systemctl status cockpit-gpu.service cockpit-gpu-archive.service
pminfo -f mmv.cockpit_gpu.device_count mmv.cockpit_gpu.busy
cockpit-bridge --packages
```

Remove the app with `sudo apt remove cockpit-gpu` or `sudo dnf remove cockpit-gpu`. Removal stops the collector and archive writer. PCP archives remain on disk.

## Migrating from the Lenovo Graphics prototype

The prototype used the `lenovo_graphics` Cockpit package and the `lenovo-gpu.service` collector. When migrating, retire both copies of the prototype package if present, under `~/.local/share/cockpit/` and `/usr/local/share/cockpit/`. Disable the old collector and retire its specific PCP logger control entry for `lenovo-gpu`. Leave the existing archives under `/var/log/pcp/pmlogger/lenovo-gpu` available for historical queries.

The current package uses **System → GPU Metrics** and records history in the dedicated `cockpit-gpu` archive.

## Feedback

Share bugs and feature requests in [GitHub Issues](https://github.com/utsavtulsyan/cockpit-gpu/issues). For bugs, include the distribution and release, `uname -m`, the output of `cockpit-bridge --version`, whether the issue affects **GPU Metrics** or the optional **Metrics** overlay, the GPU driver, and steps to reproduce.

## Development and releases

To publish a preview, run **Preview release** from the repository’s Actions tab on
`main`. The workflow uses the version in `packaging/control`, tests the package
upgrade on an Ubuntu 26.04 runner, and publishes both Debian packages, the overlay
source archive, and SHA-256 checksums as a GitHub prerelease.

Run the hardware and PCP smoke tests on the target machine with `python3 tests/smoke.py`. Run `node tests/history.cjs` to check per-device history and time-range handling. Build the release artifact with `./packaging/build-deb`. The package includes AppStream add-on metadata for repositories that publish an application catalog. [Cockpit application packaging](https://cockpit-project.org/blog/making-a-cockpit-application.html)

Before distributing a binary, run `sudo tests/package-lifecycle OLD.deb NEW.deb`
in a disposable Ubuntu 26.04 amd64 VM with systemd. To check boot startup,
install the new package again, reboot the VM, and run
`sudo tests/package-lifecycle --verify-after-reboot`.

The standalone page uses Cockpit's [package manifest and browser APIs](https://docs.cockpit-project.org/cockpit-guide/360/guide/packages.html).
It opens the [`metrics1` channel](https://github.com/cockpit-project/cockpit/blob/360/doc/protocol.md#payload-metrics1)
to read the dedicated GPU PCP archive directly.

The standalone app is MIT licensed. The AppStream metadata is CC0-1.0.

## Experimental integration with Cockpit Metrics and history

The experimental overlay is built from Cockpit **360**. When enabled, it replaces the `metrics` web
package through the [Cockpit package override mechanism](https://docs.cockpit-project.org/cockpit-guide/360/guide/packages.html#replacing-an-existing-package).
It adds a compact native GPU card, grouped service links, and a single busiest-GPU history column on
`/metrics`. The standard date picker, graph visibility menu, and timeline also
control those columns. Each GPU name in the live table links to that device’s detailed history and
processes by PCI address. CPU, memory, disk and network continue to use the standard sources,
and GPU data comes from the packaged collector's separate PCP archive.

Build the experimental companion Debian package with Node.js, npm, Git,
curl, GNU gettext, and `dpkg-deb` installed:

```sh
./integration/build-overlay
./integration/package-overlay
sudo apt install ./dist/cockpit-gpu-metrics360_0.1.0~preview9-1_all.deb
```

Installing either package leaves the overlay disabled by default. Enable it
explicitly after installing the companion package:

```sh
sudo cockpit-gpu-metrics360 enable
```

Use `cockpit-gpu-metrics360 status` to check the opt-in setting. To restore the
stock Metrics page, run `sudo cockpit-gpu-metrics360 disable`. Sign out of
Cockpit and sign in again after toggling. The setting persists across package
upgrades and is cleared when the companion package is removed.

Cockpit 360 or later is required to activate the overlay. On newer versions,
the overlay still uses the Cockpit 360 Metrics frontend. Please report
compatibility issues in [GitHub Issues](https://github.com/utsavtulsyan/cockpit-gpu/issues).
If you previously installed the overlay manually, move
`~/.local/share/cockpit/cockpit_gpu_metrics360` outside Cockpit's search path
so that copy cannot take precedence over the packaged overlay.

Publish the generated `cockpit-gpu-metrics360-source.tar.gz` alongside any
compiled overlay package. It contains the verified upstream source archive,
the integration patch, build scripts, and the pinned npm lockfile. The compiled
package includes the collected dependency license notices.

The overlay patch derives from [Cockpit tag 360](https://github.com/cockpit-project/cockpit/tree/360)
and is LGPL-2.1-or-later, as described in `integration/LGPL-2.1.txt`.
