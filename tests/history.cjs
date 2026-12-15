"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element {
    constructor() {
        this.events = {};
        this.children = new Map();
        this.style = {};
    }

    append() {}
    replaceChildren() {}
    setAttribute() {}
    addEventListener(name, callback) { this.events[name] = callback; }
    getBoundingClientRect() { return {width: 0, height: 0}; }
    cloneNode() { return new Element(); }
    querySelector(selector) {
        if (!this.children.has(selector)) this.children.set(selector, new Element());
        return this.children.get(selector);
    }
}

const root = new Element();
const get = selector => root.querySelector(selector);
get("#range").value = "15";
get("#device-template").content = {firstElementChild: new Element()};
const channels = [];
const Observer = class { observe() {} };
const context = vm.createContext({
    clearInterval, document: {hidden: true, documentElement: new Element(),
        querySelector: get, createElement: () => new Element(), addEventListener() {}},
    window: {addEventListener() {}}, MutationObserver: Observer, ResizeObserver: Observer,
    cockpit: {hidden: true, location: {path: []}, user: async () => ({id: 1000}), addEventListener() {}, channel(options) {
        const channel = new Element();
        channel.options = options;
        channel.close = () => {};
        channels.push(channel);
        return channel;
    }},
});
const run = code => vm.runInContext(code, context);
run(fs.readFileSync(path.join(__dirname, "../cockpit/graphics.js"), "utf8"));

const intel = "0000:00:02.0";
const amd = "0000:03:00.0";
context.testInventory = {
    [intel]: {driver: "i915", name: "Intel Test GPU"},
    [amd]: {driver: "amdgpu", name: "Radeon Test GPU"},
};
run("inventory = testInventory");
run("refreshHistory(true)");
const channel = channels[0];
const timestamp = Date.now() - 30000;
const instances = {instances: [intel, amd]};
const send = payload => channel.events.message(null, JSON.stringify(payload));
send({timestamp, interval: 10000, metrics: Array(8).fill(instances)});
const first = [[5, -1], [0, -1], [0, -1], [0, -1], [-1, 80],
    [-1, 1048576], [-1, 2097152], [-1, 900]];
const second = [[10, -1], [0, -1], [0, -1], [0, -1], [-1, 90],
    [-1, 1048576], [-1, 2097152], [-1, 900]];
send([first, second]);
channel.events.close(null, {});
assert.equal(run("history.length"), 2);

const output = key => run("devices.get(" + JSON.stringify(key) + ").output.textContent");
assert.match(output(intel), /Render 10.0%/);
assert.match(output(amd), /GPU load 90.0%/);
get("#sample").value = "0";
get("#sample").events.input();
assert.match(output(intel), /Render 5.0%/);
assert.match(output(amd), /GPU load 80.0%/);

run("refreshHistory()");
assert.equal(channels[1].options.timestamp, timestamp + 20000);
get("#range").value = "1440";
get("#range").events.change();
assert.equal(channels[2].options.interval, 10000);
assert.equal(channels[2].options.limit, 8641);
assert.equal(run("history.length"), 0);
run('cockpit.location.path = ["gpu", "0000:03:00.0"]; updateRoute()');
assert.equal(run("selectedGpu"), amd);
assert.equal(run("devices.get('0000:00:02.0').card.hidden"), true);
assert.equal(run("devices.get('0000:03:00.0').card.hidden"), false);
run("refreshHistory()");
assert.deepEqual(Array.from(channels[3].options.instances), [amd]);
run('cockpit.location.path = []; updateRoute()');
assert.equal(run("selectedGpu"), null);
assert.equal(run("devices.get('0000:00:02.0').card.hidden"), false);
console.log("Per-GPU history, range selection, and device links passed.");
