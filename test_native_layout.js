/* Exercise the actual one-shot program with KWin's public split/remove semantics. */
"use strict";
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const test = require("node:test");
const source = fs.readFileSync(__dirname + "/kwin/native-layout.js", "utf8");
const clone = value => JSON.parse(JSON.stringify(value));
const geometry = {x: 0, y: 0, width: 1920, height: 1080};
const leaf = (g, direction = 0, padding = 0) => ({geometry: g, direction, padding,
    minimumSize: {width: 0.15, height: 0.15}, children: []});
const root = (children = [], direction = 0, padding = 0) => ({
    ...leaf({x: 0, y: 0, width: 1, height: 1}, direction, padding), children});
const target = root([leaf({x: 0, y: 0, width: 0.5, height: 1}),
                     leaf({x: 0.75, y: 0, width: 0.25, height: 1})]);
const original = root([leaf({x: 0, y: 0, width: 0.25, height: 1}, 1, 4),
                       leaf({x: 0.25, y: 0, width: 0.5, height: 1}, 1, 4),
                       leaf({x: 0.75, y: 0, width: 0.25, height: 1}, 1, 4)], 1, 4);

class Tile {
    constructor(tree, parent, events) {
        this.parent = parent;
        this.canBeRemoved = !!parent;
        this.events = events;
        this._geometry = clone(tree.geometry);
        this._direction = tree.direction;
        this._padding = tree.padding;
        this._minimum = clone(tree.minimumSize);
        this._children = tree.children.map(t => new Tile(t, this, events));
        // QObject properties have own descriptors; no fictitious createChild API.
        Object.defineProperties(this, {
            tiles: {get: () => this._children.slice()},
            absoluteGeometry: {configurable: true, get: () => clone(geometry)},
            relativeGeometry: {configurable: true, get: () => clone(this._geometry), set: g => {
                let x = Math.max(0, g.x), y = Math.max(0, g.y);
                let width = Math.max(Math.min(1 - x, g.width), this._minimum.width);
                let height = Math.max(Math.min(1 - y, g.height), this._minimum.height);
                if (x + width > 1 || y + height > 1) return;
                if (this.parent && this.parent.layoutDirection === 0) {
                    const p = this.parent.relativeGeometry;
                    const right = Math.min(g.x + g.width, p.x + p.width);
                    const bottom = Math.min(g.y + g.height, p.y + p.height);
                    x = Math.max(g.x, p.x); y = Math.max(g.y, p.y);
                    width = Math.max(right - x, this._minimum.width);
                    height = Math.max(bottom - y, this._minimum.height);
                }
                this._geometry = {x, y, width, height}; events.push("geometry");
            }},
            layoutDirection: {get: () => this._direction, set: d => {this._direction = d; events.push("direction");}},
            padding: {get: () => this._padding, set: p => {
                if (this._padding === p) return; // Native setter propagates only on change.
                this._padding = p; this._children.forEach(t => {t.padding = p;}); events.push("padding");
            }},
            minimumSize: {get: () => clone(this._minimum), set: m => {this._minimum = clone(m); events.push("minimum");}}
        });
    }
    create(g, direction, position) {
        const t = new Tile({...leaf(g, direction, this.padding), minimumSize: this.minimumSize}, this, this.events);
        t.relativeGeometry = g;
        this._children.splice(position, 0, t);
        return t;
    }
    split(direction) {
        this.events.push("split");
        const p = this.parent;
        this.layoutDirection = direction;
        if (p && (p.tiles.length < 2 || p.layoutDirection === direction)) {
            p.layoutDirection = direction;
            const g = this.relativeGeometry;
            let next;
            if (direction === 0) next = {...g, x: g.x + 0.1, y: g.y + 0.1, width: 0.3, height: 0.2};
            else if (direction === 1) {
                this._geometry.width /= 2;
                next = {...this._geometry, x: g.x + g.width / 2};
            } else {
                this._geometry.height /= 2;
                next = {...this._geometry, y: g.y + g.height / 2};
            }
            return [this, p.create(next, direction, p.tiles.indexOf(this) + 1)];
        }
        const g = this.relativeGeometry;
        if (direction === 0) {
            const last = this.tiles.length ? this.tiles.at(-1).relativeGeometry : g;
            return [this.create({x: last.x + 0.05, y: last.y + 0.05, width: 0.3, height: 0.25}, 0, this.tiles.length)];
        }
        const first = {...g};
        first[direction === 1 ? "width" : "height"] /= 2;
        const second = {...first};
        second[direction === 1 ? "x" : "y"] += first[direction === 1 ? "width" : "height"];
        return [this.create(first, direction, this.tiles.length), this.create(second, direction, this.tiles.length)];
    }
    remove() {
        this.events.push("remove");
        if (!this.parent) return;
        const p = this.parent;
        p._children.splice(p.tiles.indexOf(this), 1);
        this.parent = null;
        if (p.parent && p.tiles.length === 1 && p.layoutDirection !== 0 && !p.tiles[0].tiles.length) {
            p.tiles[0].remove();
        }
        if (this.events.filter(e => e === "remove").length === this.events.failRemoveAt) {
            throw new Error("injected failure after native removal");
        }
    }
    snapshot() {
        return {geometry: this.relativeGeometry, direction: this.layoutDirection,
                padding: this.padding, minimumSize: this.minimumSize,
                children: this.tiles.map(t => t.snapshot())};
    }
}

function run(request, layouts, options = {}) {
    const events = [];
    Object.defineProperty(events, "failRemoveAt", {value: options.failRemoveAt});
    const roots = layouts.map(e => new Tile(e.tree, null, events));
    const other = new Tile(original, null, events);
    const output = {name: "eDP-1", geometry: clone(geometry), devicePixelRatio: 1};
    const otherOutput = {name: "HDMI-A-1", geometry: {...geometry, x: 1920}, devicePixelRatio: 1};
    if (options.readonly) Object.defineProperty(roots[0], "relativeGeometry", {get: () => clone(geometry)});
    if (options.missing) roots[0].split = undefined;
    if (options.reduced) Object.defineProperty(roots[0], "absoluteGeometry", {get: () => ({...geometry, height: 1040})});
    const workspace = {screens: [output, otherOutput], desktops: layouts.map(e => ({id: e.desktop})),
        rootTile: (screen, desktop) => screen === output ? roots[layouts.findIndex(e => e.desktop === desktop.id)] : other};
    let report;
    vm.runInNewContext(source.replace("/* SCREEN_FIT_NATIVE_REQUEST */ null", JSON.stringify(request)), {
        workspace,
        callDBus: (name, path, iface, method, payload) => {
            assert.equal(method, "Report"); assert.equal(iface, "org.screenfit.NativeLayout");
            assert.equal(path, "/ScreenFit"); report = JSON.parse(payload);
        }
    });
    assert.ok(report, "actual one-shot script reported a result");
    return {report, events, layouts: layouts.map((e, i) => ({desktop: e.desktop, tree: roots[i].snapshot()})),
            other: other.snapshot()};
}
const request = (before, targets, operation = "write") => ({reporter: "mock", output: "eDP-1",
    geometry, scale: 1, operation, before, targets});

if (process.argv.includes("--bridge")) {
    const input = JSON.parse(fs.readFileSync(0, "utf8"));
    process.stdout.write(JSON.stringify(run(input.request, input.layouts, input.options)));
} else {
    test("applies actual public API once, on all target desktops and only selected output", () => {
        const before = [{desktop: "a", tree: original}, {desktop: "b", tree: original}];
        const targets = before.map(e => ({desktop: e.desktop, tree: target}));
        const result = run(request(before, targets), before);
        assert.equal(result.report.ok, true, result.report.error);
        assert.deepEqual(result.layouts, targets);
        assert.deepEqual(result.other, original);
        assert.equal(result.events.filter(e => e === "split").length, 4);
        assert.equal(result.events.filter(e => e === "remove").length, 6);
        const again = run(request(targets, targets), targets);
        assert.equal(again.report.mutated, false);
        assert.deepEqual(again.events, []);
    });
    test("round-trip nested floating singleton under a linear original root", () => {
        const nested = clone(original);
        nested.children[0].direction = 0;
        nested.children[0].children = [leaf({x: 0.05, y: 0.05, width: 0.2, height: 0.25}, 0, 4)];
        const before = [{desktop: "a", tree: nested}];
        const applied = [{desktop: "a", tree: target}];
        assert.equal(run(request(before, applied), before).report.ok, true);
        const restored = run(request(applied, before), applied);
        assert.equal(restored.report.ok, true, restored.report.error);
        assert.deepEqual(restored.layouts, before);
    });
    test("autosave pulse preserves root padding 4, child 7, and nested override 9", () => {
        const nested = clone(original);
        nested.children[0].direction = 0;
        nested.children[0].padding = 7;
        nested.children[0].children = [leaf({x: 0.05, y: 0.05, width: 0.2, height: 0.25}, 0, 9)];
        const before = [{desktop: "a", tree: target}];
        const targets = [{desktop: "a", tree: nested}];
        const restored = run(request(before, targets), before);
        assert.equal(restored.report.ok, true, restored.report.error);
        assert.deepEqual(restored.layouts, targets);
        assert.deepEqual(restored.report.progress, [{desktop: "a", before: target, tree: nested, outcome: "complete"}]);
        assert.deepEqual(run(request(targets, targets), targets).events, []);
    });
    test("failure reports only synchronous completed/partial desktop mutation proof", () => {
        const before = [{desktop: "a", tree: original}, {desktop: "b", tree: original},
                        {desktop: "untouched", tree: original}];
        const targets = before.slice(0, 2).map(e => ({desktop: e.desktop, tree: target}));
        const result = run(request(before, targets), before, {failRemoveAt: 4});
        assert.equal(result.report.ok, false);
        assert.equal(result.report.stage, "mutation");
        assert.deepEqual(result.report.progress.map(e => [e.desktop, e.outcome]), [["a", "complete"], ["b", "partial"]]);
        assert.deepEqual(result.report.progress[0].tree, target);
        assert.deepEqual(result.report.progress[1].tree, result.layouts[1].tree);
        assert.deepEqual(result.report.progress[1].before, original);
        assert.deepEqual(result.layouts[2], before[2]);
    });
    test("restores an empty original root and only requested desktops", () => {
        const before = [{desktop: "a", tree: target}, {desktop: "new", tree: original}];
        const targets = [{desktop: "a", tree: root([], 2, 4)}];
        const result = run(request(before, targets), before);
        assert.equal(result.report.ok, true, result.report.error);
        assert.deepEqual(result.layouts[0], targets[0]);
        assert.deepEqual(result.layouts[1], before[1]);
        assert.ok(result.events.includes("padding"), "empty layout still schedules native save");
    });
    test("status reads trees with no mutating API calls", () => {
        const before = [{desktop: "a", tree: original}];
        const result = run(request(before, [], "snapshot"), before);
        assert.equal(result.report.ok, true);
        assert.deepEqual(result.events, []);
        assert.deepEqual(result.report.layouts, before);
    });
    test("unsupported, readonly, stale, and reduced work area abort before mutation", () => {
        const before = [{desktop: "a", tree: original}];
        const targets = [{desktop: "a", tree: target}];
        for (const options of [{missing: true}, {readonly: true}, {reduced: true}]) {
            const result = run({...request(before, targets), requireFullArea: true}, before, options);
            assert.equal(result.report.ok, false);
            assert.equal(result.report.mutated, false);
            assert.deepEqual(result.events, []);
        }
        const stale = run(request([{desktop: "a", tree: target}], targets), before);
        assert.equal(stale.report.ok, false);
        assert.equal(stale.report.stage, "preflight");
        assert.deepEqual(stale.report.progress, []);
        assert.deepEqual(stale.events, []);
        const missingOutput = run({...request(before, targets), output: "wrong"}, before);
        assert.equal(missingOutput.report.ok, false);
        assert.deepEqual(missingOutput.events, []);
    });
    test("source registers no event hooks, shortcuts, geometry watcher or window moves", () => {
        assert.doesNotMatch(source, /\.connect\(|registerShortcut|frameGeometry|windowList|activeWindow|manage\(/);
        assert.doesNotMatch(source, /createChildAt|setRelativeGeometry\(/);
    });
}
