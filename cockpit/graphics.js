"use strict";

const archiveInterval = 10000;
const archive = "/var/log/pcp/pmlogger/cockpit-gpu";
const series = [
    ["render", "Render", "--blue"],
    ["video", "Video", "--teal"],
    ["copy", "Copy", "--purple"],
    ["enhance", "Video enhancement", "--green"],
    ["busy", "GPU load", "--orange"],
    ["vram.used", "VRAM"],
    ["vram.total", "Total VRAM"],
    ["clock", "GPU clock"],
];
const metrics = series.map(([name]) => ({name: "mmv.cockpit_gpu." + name}));
const range = document.querySelector("#range");
const sampleControl = document.querySelector("#sample");
const sampleTime = document.querySelector("#sample-time");
const status = document.querySelector("#status");
const allGpus = document.querySelector("#all-gpus");
const pciAddress = /^[\da-f]{4}:[\da-f]{2}:[\da-f]{2}\.[0-7]$/i;
const clientStatus = document.querySelector("#client-status");
const clientTable = document.querySelector("#clients");
const deviceTemplate = document.querySelector("#device-template");
const deviceList = document.querySelector("#devices");
const devices = new Map();
let inventory = {};
let selectedGpu = gpuFromLocation();
allGpus.hidden = selectedGpu === null;
let loginUid = null;
cockpit.user().then(user => { loginUid = user.id; }).catch(() => {});
const timestampFormat = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "medium"});
let history = [];
let inspectedTime = null;
let live = null;
let replay = null;
let timer = null;
let clientRead = null;
let liveMessage = "";
let historyMessage = "";

function gpuFromLocation() {
    const path = cockpit.location.path;
    return path.length === 2 && path[0] === "gpu" && pciAddress.test(path[1])
        ? path[1].toLowerCase() : null;
}

function matchesGpu(address) {
    return selectedGpu === null || address === selectedGpu;
}

function gpuInstances() {
    return selectedGpu === null ? {} : {instances: [selectedGpu]};
}

function updateRoute() {
    const address = gpuFromLocation();
    if (address === selectedGpu) return;
    stop();
    selectedGpu = address;
    allGpus.hidden = selectedGpu === null;
    history = [];
    inspectedTime = null;
    clientTable.replaceChildren();
    clientStatus.textContent = "Loading GPU processes…";
    devices.forEach(({card}, key) => { card.hidden = !matchesGpu(key); });
    Object.keys(inventory).filter(matchesGpu).forEach(ensureDevice);
    liveMetrics({});
    showSample();
    paint();
    updateVisibility();
}

function statusText() {
    status.textContent = [liveMessage, historyMessage].filter(Boolean).join(" ");
}

function known(value) {
    return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function serviceCell(cell, service) {
    if (!service) {
        cell.textContent = "—";
        return;
    }
    const label = service.unit.replace(/\.service$/, "");
    if (service.owner !== null && service.owner !== loginUid) {
        cell.textContent = label;
        return;
    }
    const link = document.createElement("a");
    const route = "/system/services#/" + encodeURIComponent(service.unit) +
        (service.owner === null ? "" : "?owner=user");
    link.href = route;
    link.textContent = label;
    link.title = service.unit;
    link.addEventListener("click", event => {
        event.preventDefault();
        cockpit.jump(route);
    });
    cell.append(link);
}

function ensureDevice(address) {
    let device = devices.get(address);
    const info = inventory[address];
    if (!device) {
        const card = deviceTemplate.content.firstElementChild.cloneNode(true);
        const label = card.querySelector("h2");
        const canvas = card.querySelector("canvas");
        const details = card.querySelector("dl");
        const readings = new Map();
        for (const index of [0, 1, 2, 3, 4, 5, 7]) {
            const group = document.createElement("div");
            const name = document.createElement("dt");
            const value = document.createElement("dd");
            name.textContent = series[index][1];
            if (series[index][2]) name.style.color = "var(" + series[index][2] + ")";
            value.textContent = "—";
            group.append(name, value);
            details.append(group);
            readings.set(index, {group, value});
        }
        canvas.addEventListener("pointerdown", inspectChart);
        device = {card, label, canvas, readings, driver: card.querySelector(".device-driver"), output: card.querySelector(".sample-reading")};
        devices.set(address, device);
        deviceList.append(card);
    }
    device.card.hidden = !matchesGpu(address);
    const name = info?.name;
    device.label.textContent = name || address;
    device.driver.textContent = [name ? address : "", info?.driver].filter(Boolean).join(" · ");
    device.canvas.setAttribute("aria-label", "GPU utilization history for " + device.label.textContent);
    const indices = info?.driver === "i915" ? [0, 1, 2, 3] :
        ["amdgpu", "nvidia"].includes(info?.driver) ? [4, 5, 7] : [0, 1, 2, 3, 4, 5, 7];
    device.indices = indices;
    device.readings.forEach(({group}, index) => { group.hidden = !indices.includes(index); });
    return device;
}

function formatMetric(values, index) {
    const value = values[index];
    if (!known(value)) return "Unavailable";
    if (index === 5) {
        const total = known(values[6]) ? " / " + Math.round(values[6] / 2 ** 20) : "";
        return Math.round(value / 2 ** 20) + total + " MiB";
    }
    return index === 7 ? Math.round(value) + " MHz" : value.toFixed(1) + "%";
}

function liveMetrics(values) {
    Object.keys(values).filter(matchesGpu).forEach(ensureDevice);
    devices.forEach(({readings}, address) => {
        readings.forEach(({value}, index) => {
            value.textContent = formatMetric(values[address] ?? [], index);
        });
    });
}

function showSample() {
    const index = inspectedTime === null ? history.length - 1
        : history.findIndex(point => point.time >= inspectedTime);
    const point = history[index] ?? history.at(-1);
    sampleControl.max = Math.max(0, history.length - 1);
    sampleControl.disabled = history.length < 2;
    sampleControl.value = index >= 0 ? index : Math.max(0, history.length - 1);
    sampleTime.textContent = point ? timestampFormat.format(point.time) : "Waiting for recorded samples";
    sampleControl.setAttribute("aria-valuetext", sampleTime.textContent);
    devices.forEach(({output, indices}, address) => {
        const values = point?.values[address];
        output.textContent = values
            ? indices.map(metric => series[metric][1] + " " + formatMetric(values, metric)).join(" · ")
            : "";
    });
}

function duration() {
    return Number(range.value) * 60000;
}

function paint() {
    const end = Date.now();
    const start = end - duration();
    const timeLabel = new Intl.DateTimeFormat(undefined, {
        hour: "2-digit", minute: "2-digit", ...(duration() <= 900000 ? {second: "2-digit"} : {}),
    });
    devices.forEach(({canvas, indices}, address) => {
        const {width, height} = canvas.getBoundingClientRect();
        if (width < 100 || height < 60) return;
        const scale = window.devicePixelRatio || 1;
        canvas.width = Math.round(width * scale);
        canvas.height = Math.round(height * scale);
        const ctx = canvas.getContext("2d");
        ctx.scale(scale, scale);
        const css = getComputedStyle(canvas);
        const left = 38, right = width - 10, top = 12, bottom = height - 25;
        const x = time => left + (time - start) / (end - start) * (right - left);
        const y = value => bottom - value / 100 * (bottom - top);
        ctx.font = "12px system-ui";
        ctx.textBaseline = "middle";
        [0, 25, 50, 75, 100].forEach(tick => {
            ctx.strokeStyle = css.getPropertyValue("--line");
            ctx.fillStyle = css.getPropertyValue("--muted");
            ctx.beginPath();
            ctx.moveTo(left, y(tick));
            ctx.lineTo(right, y(tick));
            ctx.stroke();
            ctx.textAlign = "right";
            ctx.fillText(tick + "%", left - 4, y(tick));
        });
        for (const fraction of [0, 0.5, 1]) {
            const time = start + (end - start) * fraction;
            ctx.textAlign = fraction === 0 ? "left" : fraction === 1 ? "right" : "center";
            ctx.fillText(timeLabel.format(time), x(time), bottom + 15);
        }
        for (const index of indices.filter(metric => series[metric][2])) {
            ctx.strokeStyle = css.getPropertyValue(series[index][2]);
            ctx.fillStyle = ctx.strokeStyle;
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            let last = null;
            for (const {time, values, interval} of history) {
                const value = values[address]?.[index];
                if (time < start || time > end || !known(value)) {
                    last = null;
                    continue;
                }
                if (last === null || time - last > interval * 1.5) ctx.moveTo(x(time), y(value));
                else ctx.lineTo(x(time), y(value));
                ctx.fillRect(x(time) - 0.7, y(value) - 0.7, 1.4, 1.4);
                last = time;
            }
            ctx.stroke();
        }
        if (inspectedTime !== null && inspectedTime >= start && inspectedTime <= end) {
            ctx.strokeStyle = css.getPropertyValue("--muted");
            ctx.setLineDash([4, 4]);
            ctx.beginPath();
            ctx.moveTo(x(inspectedTime), top);
            ctx.lineTo(x(inspectedTime), bottom);
            ctx.stroke();
        }
    });
}

function metricsChannel(source, options, sample, closed) {
    const channel = cockpit.channel({payload: "metrics1", source, metrics, ...options});
    let time = null;
    let interval = options.interval;
    let instances = [];
    channel.addEventListener("message", (_event, message) => {
        const data = JSON.parse(message);
        if (!Array.isArray(data)) {
            time = data.timestamp;
            interval = data.interval;
            instances = data.metrics.map(metric => metric.instances ?? []);
            return;
        }
        if (time === null) return;
        const points = data.map(row => {
            const values = Object.create(null);
            instances.forEach((addresses, index) => {
                addresses.forEach((address, position) => {
                    if (!Object.hasOwn(values, address)) values[address] = [];
                    values[address][index] = row[index]?.[position];
                });
            });
            const point = {time, values, interval};
            time += interval;
            return point;
        });
        sample(points);
    });
    channel.addEventListener("close", (_event, detail) => closed(detail));
    return channel;
}

function refreshHistory(reset = false) {
    if (reset) {
        const old = replay;
        replay = null;
        old?.close();
        history = [];
        inspectedTime = null;
        showSample();
        paint();
    }
    if (replay) return;
    const span = duration();
    const next = history.at(-1)?.time + archiveInterval;
    const start = Number.isFinite(next) ? next : -span;
    const points = [];
    historyMessage = history.length ? "" : "Loading history…";
    statusText();
    const channel = metricsChannel(archive, {
        timestamp: start, interval: archiveInterval, limit: Math.ceil(span / archiveInterval) + 1,
        ...gpuInstances(),
    }, batch => points.push(...batch), detail => {
        if (replay !== channel) return;
        replay = null;
        const cutoff = Date.now() - span;
        const newest = history.at(-1)?.time ?? 0;
        history = history.concat(points.filter(point => point.time > newest))
            .filter(point => point.time >= cutoff && Object.values(point.values).some(values => values.some(known)));
        if (inspectedTime !== null && inspectedTime < cutoff) inspectedTime = null;
        historyMessage = history.length ? "" : detail.problem && detail.problem !== "not-found"
            ? "GPU history is unavailable." : "Waiting for the GPU archive.";
        statusText();
        history.forEach(point => Object.keys(point.values).filter(matchesGpu).forEach(address => {
            if (!devices.has(address)) ensureDevice(address);
        }));
        showSample();
        paint();
    });
    replay = channel;
}

async function refreshClients() {
    if (clientRead) return;
    const file = cockpit.file("/run/cockpit-gpu/clients.json", {syntax: JSON});
    clientRead = file;
    try {
        const snapshot = await file.read();
        if (clientRead !== file) return;
        clientTable.replaceChildren();
        if (!snapshot || Date.now() - 1000 * snapshot.at > 30000) {
            clientStatus.textContent = "Waiting for current process data.";
            return;
        }
        const clients = snapshot.clients.filter(client => matchesGpu(client.gpu));
        for (const client of clients) {
            const row = clientTable.insertRow();
            const activity = client.active === null ? "Device open" : client.active ? "Active" : "Idle during sample";
            for (const value of [client.gpu, client.name, client.user, client.pid, activity])
                row.insertCell().textContent = value;
            serviceCell(row.insertCell(), client.service);
        }
        clientStatus.textContent = clients.length
            ? "Device open indicates a GPU client whose engine activity is unavailable."
            : selectedGpu === null ? "No processes have a GPU open." : "No processes have this GPU open.";
    } catch {
        if (clientRead !== file) return;
        clientTable.replaceChildren();
        clientStatus.textContent = "GPU process data is unavailable for this session.";
    } finally {
        if (clientRead === file) clientRead = null;
        file.close();
    }
}

async function refreshInventory() {
    const file = cockpit.file("/run/cockpit-gpu/devices.json", {syntax: JSON});
    try {
        inventory = await file.read() ?? {};
        Object.keys(inventory).filter(matchesGpu).forEach(ensureDevice);
        if (selectedGpu !== null && !inventory[selectedGpu]) {
            liveMessage = "GPU " + selectedGpu + " is not currently detected.";
            statusText();
        } else if (!Object.keys(inventory).length && !devices.size) {
            liveMessage = "No supported Intel, AMD, or NVIDIA GPUs detected.";
            statusText();
        }
    } catch {
        liveMessage = "GPU collector inventory is unavailable.";
        statusText();
    } finally {
        file.close();
    }
}

function stop() {
    clearInterval(timer);
    timer = null;
    const channels = [live, replay, clientRead];
    live = replay = clientRead = null;
    channels.forEach(channel => channel?.close());
}

function updateVisibility() {
    if (cockpit.hidden || document.hidden) {
        stop();
        return;
    }
    if (timer) return;
    let ticks = 0;
    const refresh = () => {
        if (!live) {
            liveMessage = "Connecting to GPU metrics…";
            statusText();
            const channel = metricsChannel("pmcd", {interval: 10000, ...gpuInstances()}, batch => {
                if (!batch.length) return;
                const readings = batch.at(-1).values;
                liveMetrics(readings);
                liveMessage = Object.keys(readings).some(matchesGpu) ? "" : selectedGpu === null
                    ? "No supported Intel, AMD, or NVIDIA GPUs detected."
                    : "Live metrics are unavailable for GPU " + selectedGpu + ".";
                statusText();
            }, () => {
                if (live !== channel) return;
                live = null;
                liveMetrics({});
                liveMessage = "GPU sampler unavailable.";
                statusText();
            });
            live = channel;
        }
        refreshClients();
        if (ticks++ % 6 === 0) {
            refreshInventory();
            refreshHistory();
        }
    };
    refresh();
    timer = setInterval(refresh, 5000);
}

new ResizeObserver(paint).observe(document.querySelector(".cards"));
new MutationObserver(paint).observe(document.documentElement, {attributeFilter: ["class"]});
cockpit.addEventListener("locationchanged", updateRoute);
range.addEventListener("change", () => refreshHistory(true));
sampleControl.addEventListener("input", () => {
    const index = Number(sampleControl.value);
    inspectedTime = index === history.length - 1 ? null : history[index].time;
    showSample();
    paint();
});
function inspectChart(event) {
    const canvas = event.currentTarget;
    if (!history.length) return;
    const end = Date.now();
    const bounds = canvas.getBoundingClientRect();
    const position = Math.max(0, Math.min(1, (event.clientX - bounds.left - 38) / (bounds.width - 48)));
    const target = end - duration() * (1 - position);
    const closest = history.reduce((best, point) =>
        Math.abs(point.time - target) < Math.abs(best.time - target) ? point : best);
    inspectedTime = closest.time;
    showSample();
    paint();
}
document.addEventListener("visibilitychange", updateVisibility);
cockpit.addEventListener("visibilitychange", updateVisibility);
window.addEventListener("pagehide", stop);
updateVisibility();
