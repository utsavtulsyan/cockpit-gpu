Name:           cockpit-gpu
Version:        %{app_version}
Release:        %{app_release}
Summary:        GPU metrics and history for Cockpit
License:        MIT AND CC0-1.0
URL:            https://github.com/utsavtulsyan/cockpit-gpu
Source0:        %{name}.tar.gz
BuildArch:      noarch
Requires:       cockpit-system
Requires:       pcp
Requires:       python3 >= 3.9
Requires:       python3-pcp
Requires:       pciutils
Requires:       systemd
Requires:       systemd-libs

%description
Adds a Cockpit page for live Intel i915, AMD amdgpu, and NVIDIA metrics, PCP
history, and processes with graphics devices open.

%prep
%setup -q -c

%install
./packaging/stage "%{buildroot}"

%post
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload || :
    if [ "$1" -gt 1 ]; then
        systemctl try-restart cockpit-gpu.service cockpit-gpu-archive.service || :
    fi
fi

%preun
if [ "$1" -eq 0 ] && [ -d /run/systemd/system ]; then
    systemctl disable --now cockpit-gpu-archive.service cockpit-gpu.service || :
    /usr/libexec/cockpit-gpu/archive stop || :
fi

%postun
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload || :
fi

%files
%license /usr/share/doc/cockpit-gpu/copyright
%doc /usr/share/doc/cockpit-gpu/README.md
%dir /usr/share/doc/cockpit-gpu
%config(noreplace) /etc/pcp/pmlogger/config.cockpit-gpu
/usr/lib/systemd/system/cockpit-gpu.service
/usr/lib/systemd/system/cockpit-gpu-archive.service
/usr/libexec/cockpit-gpu/
/usr/share/cockpit-gpu/
/usr/share/cockpit/cockpit_gpu/
/usr/share/metainfo/io.github.utsavtulsyan.cockpit_gpu.metainfo.xml
