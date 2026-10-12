"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");
const source = fs.readFileSync(__dirname + "/kwin/contents/code/main.js", "utf8");
const config = {
    schema: 1, kwinVersion: "6.7.3", target: {x: 1440, y: 0, width: 480, height: 1080},
    output: {name: "eDP-1", x: 0, y: 0, width: 1920, height: 1080, scale: 1},
    calibration: {uuid: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", application: "screen-fit-calibration-fixture"},
    testOnly: false
};
function signal() {
    const slots = [];
    return {connect(fn) { slots.push(fn); }, emit(...args) { slots.slice().forEach(fn => fn(...args)); }};
}
function signals(object, names) { names.forEach(name => { object[name] = signal(); }); return object; }
function harness(options = {}) {
    const output = signals({name: "eDP-1", geometry: {x: 0, y: 0, width: 1920, height: 1080}, devicePixelRatio: 1},
        ["geometryChanged", "scaleChanged", "transformChanged", "currentModeChanged", "aboutToChange"]);
    const root = {parent: null, padding: 0, relativeGeometry: {x: 0, y: 0, width: 1, height: 1},
        absoluteGeometry: {...output.geometry}, tiles: []};
    [[0, 0, .5, 1], [.5, 0, .5, 1], [0, 0, 1, .5], [0, .5, 1, .5],
        [0, 0, .5, .5], [.5, 0, .5, .5], [0, .5, .5, .5], [.5, .5, .5, .5]].forEach((r, i) => {
        root.tiles.push({parent: root, positionInLayout: i, padding: 0, tiles: [],
            relativeGeometry: {x: r[0], y: r[1], width: r[2], height: r[3]},
            absoluteGeometry: {x: r[0] * 1920, y: r[1] * 1080, width: r[2] * 1920, height: r[3] * 1080}});
    });
    const custom = {parent: null, layoutDirection: 1, tiles: []};
    const w = signals({output, normalWindow: true, managed: true, deleted: false, specialWindow: false,
        popupWindow: false, outline: false, resizeable: true, fullScreen: false, minimized: false,
        maximizeMode: 0, resize: false, move: false, tile: options.initialRight ? root.tiles[1] : null,
        minSize: {width: 100, height: 100}, maxSize: {width: 2147483647, height: 2147483647},
        internalId: "{" + config.calibration.uuid + "}", resourceClass: config.calibration.application},
    ["requestedTileChanged", "interactiveMoveResizeStarted", "interactiveMoveResizeFinished",
        "frameGeometryChanged", "fullScreenChanged", "minimizedChanged", "maximizedChanged",
        "maximizedAboutToChange", "outputChanged", "desktopsChanged", "activitiesChanged", "windowClassChanged", "closed"]);
    let frame = {x: 300, y: 100, width: 700, height: 700};
    const writes = [];
    let queuedGeometry = null;
    Object.defineProperty(w, "frameGeometry", {
        get() { return frame; },
        set(value) { writes.push({...value});
            if (options.deferredNative) { queuedGeometry = {...value}; return; }
            frame = {...value}; w.frameGeometryChanged.emit();
            if (options.recursive) { w.requestedTileChanged.emit(); } }
    });
    Object.defineProperty(w, "clientGeometry", {configurable: true, get() {
        return {x: frame.x + 5, y: frame.y + 25, width: frame.width - 10, height: frame.height - 30};
    }});
    const desktop = {};
    const workspace = signals({screens: [output], windowList: () => [w],
        supportInformation: () => "KWin version: " + (options.version || "6.7.3") + "\n",
        rootTile: () => custom, currentDesktopForScreen: () => desktop,
        clientArea: () => options.area || output.geometry}, ["windowAdded", "windowRemoved", "screensChanged"]);
    const logs = [];
    if (options.setup) { options.setup({w, workspace, output, root, custom}); }
    vm.runInNewContext(source.replace("/* SCREEN_FIT_CONFIG */ null", JSON.stringify(options.config || config)),
        {workspace, KWin: {MaximizeArea: 2}, console: {log: value => logs.push(value)}});
    return {w, workspace, output, root, custom, writes, logs,
        request(tile = root.tiles[1]) {
            // KWin requests native geometry BEFORE emitting requestedTileChanged.
            if (tile !== w.tile) {
                w.tile = tile;
                if (tile) {
                    if (options.deferredNative) { queuedGeometry = {...tile.absoluteGeometry}; }
                    else { frame = {...tile.absoluteGeometry}; w.frameGeometryChanged.emit(); }
                }
                w.requestedTileChanged.emit();
            }
        },
        geometry(value) { frame = {...value}; w.frameGeometryChanged.emit(); },
        commit() {
            if (queuedGeometry) { frame = queuedGeometry; queuedGeometry = null; w.frameGeometryChanged.emit(); }
        },
        start(kind = "move") { w.move = kind === "move"; w.resize = kind === "resize"; w.interactiveMoveResizeStarted.emit(); },
        clearFlags() { w.move = false; w.resize = false; },
        finish() { w.move = false; w.resize = false; w.interactiveMoveResizeFinished.emit(); }
    };
}
test("native right request has exactly one synchronous frame write; tile association stays", () => {
    const h = harness({recursive: true}); h.request();
    assert.deepEqual(h.writes, [config.target]); assert.equal(h.w.tile, h.root.tiles[1]);
    h.w.requestedTileChanged.emit(); h.w.frameGeometryChanged.emit();
    assert.equal(h.writes.length, 1);
    assert.equal(h.logs.filter(s => s.includes("frame requested:")).length, 1);
    assert.ok(h.logs.some(s => s.includes(config.calibration.uuid + " frame requested: " + JSON.stringify(config.target))));
    h.request(null); h.request(); assert.equal(h.writes.length, 2);
});
test("ordinary drag-end request defers until finish despite cleared KWin flags", () => {
    const h = harness(); h.start(); h.clearFlags(); h.request(); assert.equal(h.writes.length, 0);
    h.finish(); assert.deepEqual(h.writes, [config.target]); h.finish(); assert.equal(h.writes.length, 1);
});
test("startup initial right tile is never evaluated for resizing", () => {
    const h = harness({initialRight: true}); h.w.frameGeometryChanged.emit(); h.w.requestedTileChanged.emit();
    assert.equal(h.writes.length, 0);
});
test("left, top, bottom, corners, floating, and geometry-only right shapes never trigger", () => {
    const h = harness(); [0, 2, 3, 4, 5, 6, 7].forEach(i => h.request(h.root.tiles[i]));
    h.request(null); h.geometry(h.root.tiles[1].absoluteGeometry); assert.equal(h.writes.length, 0);
});
test("custom root and structurally altered native layouts fail closed", () => {
    const mutations = [({root}) => { root.layoutDirection = 1; },
        ({root, workspace}) => { workspace.rootTile = () => root; },
        ({root}) => { root.padding = 4; },
        ({root}) => { root.tiles[0].relativeGeometry.width = .6; },
        ({root}) => { root.tiles[7].padding = 1; },
        ({root}) => { root.tiles[3].parent = {}; },
        ({root}) => { root.tiles[2] = root.tiles[1]; },
        ({root}) => { root.tiles[0].absoluteGeometry.width = 959; },
        ({root}) => { root.tiles[1].positionInLayout = 0; },
        ({root}) => { root.tiles[5].tiles = [{}]; }];
    mutations.forEach(setup => { const h = harness({setup}); h.request(); assert.equal(h.writes.length, 0); });
});
test("mid-move new right request queues and is consumed exactly once at finish", () => {
    const h = harness({recursive: true}); h.start(); h.request();
    h.w.requestedTileChanged.emit(); h.w.frameGeometryChanged.emit();
    assert.equal(h.writes.length, 0);
    h.finish(); h.finish(); h.w.requestedTileChanged.emit(); h.w.frameGeometryChanged.emit();
    assert.deepEqual(h.writes, [config.target]);
});
test("native left, every corner, and custom starts dragged loose accept new native right", () => {
    const starts = [0, 4, 5, 6, 7, "custom"];
    starts.forEach(index => {
        [false, true].forEach(clearBeforeRequest => {
            const h = harness({setup: ({w, root, custom}) => {
                w.tile = index === "custom" ? {parent: custom, positionInLayout: 1,
                    absoluteGeometry: {x: 960, y: 0, width: 960, height: 1080}} : root.tiles[index];
            }});
            h.start(); h.request(null);
            if (clearBeforeRequest) { h.clearFlags(); }
            h.request(); assert.equal(h.writes.length, 0);
            h.finish(); h.finish(); assert.deepEqual(h.writes, [config.target]);
        });
    });
});
test("resize, nested interaction and unknown startup are conservative", () => {
    const resize = harness(); resize.start("resize"); resize.clearFlags(); resize.request(); resize.finish();
    assert.equal(resize.writes.length, 0);
    const nested = harness(); nested.start(); nested.start(); nested.clearFlags(); nested.request(); nested.finish();
    assert.equal(nested.writes.length, 0);
    const unknown = harness({setup: ({w}) => { w.move = true; }});
    unknown.clearFlags(); unknown.request(); unknown.finish(); assert.equal(unknown.writes.length, 0);
});
test("initial native right dragged loose accepts a new right token at finish", () => {
    [false, true].forEach(clearBeforeRequest => {
        const h = harness({initialRight: true}); h.start(); h.request(null);
        if (clearBeforeRequest) { h.clearFlags(); }
        h.request(); assert.equal(h.writes.length, 0);
        h.finish(); h.finish(); assert.deepEqual(h.writes, [config.target]);
    });
});
test("already applied right can be re-dragged and snapped with one additional write", () => {
    const h = harness({recursive: true}); h.request(); h.start(); h.request(null); h.request();
    assert.deepEqual(h.writes, [config.target]);
    h.finish(); h.w.requestedTileChanged.emit(); h.finish();
    assert.deepEqual(h.writes, [config.target, config.target]);
});
test("left geometry and request supersede only the old right token in a move", () => {
    const h = harness(); h.start(); h.request(); h.request(h.root.tiles[0]); h.request();
    assert.equal(h.writes.length, 0); h.finish(); assert.deepEqual(h.writes, [config.target]);
});
test("floating geometry and null request supersede only the old right token in a move", () => {
    const h = harness(); h.start(); h.request();
    h.geometry({x: 100, y: 100, width: 500, height: 500}); h.request(null); h.request();
    assert.equal(h.writes.length, 0); h.finish(); assert.deepEqual(h.writes, [config.target]);
});
test("competing geometry cancels a token but a later new right in the same move is allowed", () => {
    const h = harness(); h.start(); h.request();
    h.geometry({x: 100, y: 100, width: 500, height: 500});
    h.w.requestedTileChanged.emit(); assert.equal(h.writes.length, 0);
    h.request(null); h.request(); h.finish(); assert.deepEqual(h.writes, [config.target]);
});
test("state changes cancel the token and recovered eligibility permits a new right", () => {
    [["fullScreenChanged", "fullScreen", true, false],
        ["minimizedChanged", "minimized", true, false],
        ["maximizedChanged", "maximizeMode", 3, 0]].forEach(([name, property, invalid, valid]) => {
        const h = harness(); h.start(); h.request(); h.w[property] = invalid; h.w[name].emit();
        h.request(null); h.request(); h.finish(); assert.equal(h.writes.length, 0);
        const recovered = harness(); recovered.start(); recovered.request();
        recovered.w[property] = invalid; recovered.w[name].emit();
        recovered.w[property] = valid; recovered.w[name].emit();
        recovered.request(null); recovered.request(); recovered.finish();
        assert.deepEqual(recovered.writes, [config.target]);
    });
});
test("drag without a new right and restoration to non-right never assign", () => {
    const unchanged = harness({initialRight: true}); unchanged.start();
    unchanged.w.requestedTileChanged.emit(); unchanged.finish(); assert.equal(unchanged.writes.length, 0);
    [null, 0].forEach(restored => {
        const h = harness({initialRight: true}); h.start(); h.request(null); h.request();
        h.request(restored === null ? null : h.root.tiles[restored]); h.finish();
        assert.equal(h.writes.length, 0);
    });
});
test("deferred native half request is overwritten even when the actual frame already equals target", () => {
    const h = harness({deferredNative: true}); h.geometry(config.target); h.request();
    assert.deepEqual(h.w.frameGeometry, config.target);
    assert.deepEqual(h.writes, [config.target]);
    h.commit(); assert.deepEqual(h.w.frameGeometry, config.target);
    h.w.requestedTileChanged.emit(); h.w.frameGeometryChanged.emit(); assert.equal(h.writes.length, 1);
});
test("window output change blocks the interaction even if a later right request arrives", () => {
    const h = harness(); h.start(); h.request(); h.w.outputChanged.emit();
    h.request(null); h.request(); h.finish(); assert.equal(h.writes.length, 0);
});
test("pending tokens yield to competing geometry/state, left request, and close", () => {
    const actions = [h => h.geometry({x: 100, y: 100, width: 500, height: 500}),
        h => h.w.fullScreenChanged.emit(), h => h.w.maximizedAboutToChange.emit(3),
        h => h.w.minimizedChanged.emit(), h => h.w.outputChanged.emit(),
        h => h.w.desktopsChanged.emit(), h => h.w.windowClassChanged.emit(),
        h => h.request(h.root.tiles[0]), h => h.w.closed.emit(),
        h => h.workspace.windowRemoved.emit(h.w)];
    actions.forEach(action => {
        [false, true].forEach(clearBeforeRequest => {
            const h = harness(); h.start();
            if (clearBeforeRequest) { h.clearFlags(); }
            h.request(); action(h); h.finish();
            assert.equal(h.writes.length, 0);
        });
    });
});
test("manual geometry changes and client refusal after assignment are never repaired", () => {
    const h = harness(); h.request(); h.start("resize"); h.geometry({x: 1400, y: 0, width: 520, height: 1080}); h.finish();
    h.w.frameGeometryChanged.emit(); assert.equal(h.writes.length, 1);
    const refusal = harness(); refusal.request(); refusal.geometry(refusal.root.tiles[1].absoluteGeometry);
    refusal.w.frameGeometryChanged.emit(); assert.equal(refusal.writes.length, 1);
    assert.ok(refusal.logs.some(s => s.includes("yielded")));
});
test("normal/live/managed/resizable/state/output constraints are strict", () => {
    [{fullScreen: true}, {minimized: true}, {maximizeMode: 1}, {maximizeMode: 2}, {maximizeMode: 3},
        {normalWindow: false}, {managed: false}, {deleted: true}, {specialWindow: true},
        {popupWindow: true}, {outline: true}, {resizeable: false}, {output: {}}, {move: true}].forEach(properties => {
        const h = harness({setup: ({w}) => Object.assign(w, properties)}); h.request(); assert.equal(h.writes.length, 0);
    });
});
test("min/max constraints include client decoration deltas and log once per reason", () => {
    const h = harness({setup: ({w}) => { w.minSize.width = 471; }});
    h.request(); h.request(null); h.request(); assert.equal(h.writes.length, 0);
    assert.equal(h.logs.filter(s => s.includes("minimum client size")).length, 1);
    const max = harness({setup: ({w}) => { w.maxSize.height = 1049; }}); max.request(); assert.equal(max.writes.length, 0);
    const edge = harness({setup: ({w}) => { w.minSize = {width: 470, height: 1050}; }}); edge.request();
    assert.equal(edge.writes.length, 1);
    const invalid = harness({setup: ({w}) => { w.minSize.width = NaN; }}); invalid.request(); assert.equal(invalid.writes.length, 0);
    const decoration = harness({setup: ({w}) => {
        Object.defineProperty(w, "clientGeometry", {get: () => ({x: 0, y: 0, width: 2000, height: 1080})});
    }}); decoration.request(); assert.equal(decoration.writes.length, 0);
});
test("version, config, output, workarea and absent APIs fail closed", () => {
    const variants = [{version: "6.7.30"}, {version: "6.7.2"}, {config: {...config, schema: 2}},
        {config: {...config, target: {...config.target, width: 0}}},
        {area: {x: 0, y: 30, width: 1920, height: 1050}},
        {setup: ({workspace}) => { delete workspace.rootTile; }},
        {setup: ({workspace}) => { workspace.screens.push({}); }},
        {setup: ({output}) => { output.devicePixelRatio = 1.25; }},
        {setup: ({output}) => { delete output.transformChanged; }},
        {setup: ({w}) => { delete w.requestedTileChanged; }},
        {setup: ({w}) => { delete w.resizeable; }}];
    variants.forEach(options => { const h = harness(options); if (h.w.requestedTileChanged) { h.request(); }
        assert.equal(h.writes.length, 0); });
});
test("runtime topology, geometry, scale, transform and mode changes permanently invalidate", () => {
    ["geometryChanged", "scaleChanged", "transformChanged", "currentModeChanged", "aboutToChange", "screensChanged"].forEach(name => {
        const h = harness(); h.start(); h.clearFlags(); h.request();
        (name === "screensChanged" ? h.workspace : h.output)[name].emit(); h.finish();
        h.request(null); h.request(); assert.equal(h.writes.length, 0);
    });
});
test("testOnly requires both exact UUID and application, including later class changes", () => {
    const c = {...config, testOnly: true}; const good = harness({config: c}); good.request(); assert.equal(good.writes.length, 1);
    ["internalId", "resourceClass"].forEach(key => {
        const h = harness({config: c, setup: ({w}) => { w[key] = "different"; }}); h.request(); assert.equal(h.writes.length, 0);
    });
    good.request(null); good.w.resourceClass = "changed"; good.w.windowClassChanged.emit(); good.request();
    assert.equal(good.writes.length, 1);
});
test("different embedded calibration identity permits production and restricts testOnly to that identity", () => {
    const calibration = {uuid: "12345678-abcd-4321-9876-0123456789ab", application: "new-calibration"};
    const production = harness({config: {...config, calibration}});
    production.request(); assert.deepEqual(production.writes, [config.target]);
    const c = {...config, calibration, testOnly: true};
    const old = harness({config: c}); old.request(); assert.equal(old.writes.length, 0);
    const setup = ({w}) => { w.internalId = "{" + calibration.uuid + "}"; w.resourceClass = calibration.application; };
    const matched = harness({config: c, setup}); matched.request(); assert.deepEqual(matched.writes, [config.target]);
    ["internalId", "resourceClass"].forEach(key => {
        const h = harness({config: c, setup: state => { setup(state); state.w[key] = "different"; }});
        h.request(); assert.equal(h.writes.length, 0);
    });
});
test("embedded calibration must contain canonical UUID and nonempty application strings", () => {
    [null, {uuid: "invalid", application: "app"}, {uuid: 42, application: "app"},
        {...config.calibration, uuid: config.calibration.uuid.toUpperCase()},
        {...config.calibration, application: ""}, {...config.calibration, application: "   "},
        {...config.calibration, application: 42}].forEach(calibration => {
        const h = harness({config: {...config, calibration}}); h.request(); assert.equal(h.writes.length, 0);
        assert.ok(h.logs.some(s => s.includes("unsupported configuration")));
    });
});
test("new windows attach once via windowAdded and initial geometry is untouched", () => {
    const h = harness({setup: ({workspace}) => { workspace.windowList = () => []; }});
    h.request(); assert.equal(h.writes.length, 0);
    h.workspace.windowAdded.emit(h.w); h.workspace.windowAdded.emit(h.w);
    h.w.frameGeometryChanged.emit(); assert.equal(h.writes.length, 0);
    h.request(null); h.request();
    assert.equal(h.writes.length, 1);
});
test("unconfigured package is inert and contains exactly one staging expression", () => {
    assert.equal(source.split("/* SCREEN_FIT_CONFIG */ null").length - 1, 1);
    const logs = []; vm.runInNewContext(source, {console: {log: value => logs.push(value)}});
    assert.ok(logs[0].includes("inert"));
});
test("diagnostic only reports exactly matched calibration and tile structure", () => {
    const diagnostic = fs.readFileSync(__dirname + "/kwin/diagnostics/calibration-readonly.js", "utf8");
    const h = harness(); h.w.tile = h.root.tiles[1];
    const logs = []; const other = {internalId: "other", resourceClass: "other"};
    vm.runInNewContext(diagnostic, {console: {log: value => logs.push(value)}});
    assert.equal(logs.length, 1); assert.ok(logs[0].includes("unconfigured"));
    logs.length = 0;
    ["tile", "frameGeometry", "minSize", "output"].forEach(key => {
        Object.defineProperty(other, key, {get() { throw new Error("unmatched window read: " + key); }});
    });
    const workspace = {...h.workspace, windowList: () => [h.w, other]};
    workspace.supportInformation = () => "KWin version: 6.7.3\nprivate support information\n";
    const configured = diagnostic.replace("/* SCREEN_FIT_DIAGNOSTIC_TARGET */ null", JSON.stringify(config.calibration));
    const run = () => vm.runInNewContext(configured, {workspace, KWin: {MaximizeArea: 2},
        console: {log: value => logs.push(value)}});
    run();
    assert.equal(h.writes.length, 0); assert.equal(logs.length, 2);
    assert.ok(logs[1].includes("matched calibration requested tile reference"));
    const metadata = JSON.parse(logs[0].split("screen-fit-calibration-readonly: ")[1]);
    assert.equal(metadata.kwinVersion, "6.7.3"); assert.equal(metadata.support, undefined);
    assert.deepEqual(metadata.workArea, h.output.geometry);
    assert.equal(metadata.signals.interactiveMoveResizeFinished, true);
    assert.ok(!logs.join("").includes("private support information"));
    h.w.tile = null; logs.length = 0;
    run();
    const floating = JSON.parse(logs[1].split("screen-fit-calibration-readonly: ")[1]);
    assert.equal(floating.currentParent, null); assert.deepEqual(floating.siblings, []);
    assert.ok(floating.nativeRootDiscovery.includes("unavailable"));
    assert.ok(floating.recommendation.includes("left-snap only the exact matched calibration window"));
    assert.equal(h.writes.length, 0);
    workspace.windowList = () => [other]; logs.length = 0;
    run();
    assert.equal(logs.length, 1); assert.ok(logs[0].includes("unavailable"));
    h.w.internalId = "{12345678-abcd-4321-9876-0123456789ab}";
    workspace.windowList = () => [h.w, other]; logs.length = 0; run();
    assert.equal(logs.length, 1); assert.ok(logs[0].includes("unavailable"));
});
