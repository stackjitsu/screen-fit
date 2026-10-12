// Source is inert until the staging manager embeds its prevalidated configuration.
var SCREEN_FIT_CONFIG = /* SCREEN_FIT_CONFIG */ null;

(function () {
    "use strict";
    var config = SCREEN_FIT_CONFIG;
    var authorized = false;
    var output;
    var records = [];
    var defaults = [
        [0, 0, 0.5, 1], [0.5, 0, 0.5, 1],
        [0, 0, 1, 0.5], [0, 0.5, 1, 0.5],
        [0, 0, 0.5, 0.5], [0.5, 0, 0.5, 0.5],
        [0, 0.5, 0.5, 0.5], [0.5, 0.5, 0.5, 0.5]
    ];

    function log(reason) { console.log("screen-fit-right: " + reason); }
    function finite(n) { return typeof n === "number" && isFinite(n); }
    function rect(r) {
        return r && finite(r.x) && finite(r.y) && finite(r.width) &&
            finite(r.height) && r.width > 0 && r.height > 0;
    }
    function same(a, b) {
        return rect(a) && rect(b) && a.x === b.x && a.y === b.y &&
            a.width === b.width && a.height === b.height;
    }
    function tuple(r, a) {
        return same(r, {x: a[0], y: a[1], width: a[2], height: a[3]});
    }
    function signal(object, name) {
        return object && object[name] && typeof object[name].connect === "function";
    }
    function uuid(w) { return String(w.internalId).replace(/[{}]/g, "").toLowerCase(); }
    function invalidate() {
        if (authorized) { log("output authorization invalidated; reload after revalidation"); }
        authorized = false;
        records.forEach(function (r) { r.pending = null; r.expected = null; });
    }
    function outputMatches() {
        var screens = workspace.screens;
        return authorized && screens && screens.length === 1 && screens[0] === output &&
            output.name === config.output.name && same(output.geometry, config.output) &&
            output.devicePixelRatio === config.output.scale;
    }
    // Source: v6.7.3 tiles/quicktile.cpp. A rectangle alone is never authority.
    function nativeRight(tile) {
        if (!tile || !tile.parent || tile.positionInLayout !== 1) { return false; }
        var root = tile.parent;
        var children = root.tiles;
        var desktop = workspace.currentDesktopForScreen(output);
        if (!desktop || root === workspace.rootTile(output, desktop) || root.parent !== null ||
            typeof root.layoutDirection !== "undefined" || root.padding !== 0 ||
            !tuple(root.relativeGeometry, [0, 0, 1, 1]) ||
            !same(root.absoluteGeometry, config.output) || !children || children.length !== 8 ||
            children[1] !== tile) { return false; }
        for (var i = 0; i < 8; i++) {
            var child = children[i];
            if (!child || child.parent !== root || child.positionInLayout !== i ||
                typeof child.layoutDirection !== "undefined" || child.padding !== 0 ||
                !child.tiles || child.tiles.length !== 0 || !tuple(child.relativeGeometry, defaults[i])) {
                return false;
            }
            for (var j = 0; j < i; j++) { if (children[j] === child) { return false; } }
            var d = defaults[i];
            if (!same(child.absoluteGeometry, {
                x: config.output.x + d[0] * config.output.width,
                y: config.output.y + d[1] * config.output.height,
                width: d[2] * config.output.width, height: d[3] * config.output.height
            })) { return false; }
        }
        return true;
    }
    function report(r, reason) {
        if (!r.reported[reason]) {
            r.reported[reason] = true;
            log(uuid(r.window) + " skipped: " + reason);
        }
        return false;
    }
    function eligible(r) {
        var w = r.window;
        if (!r.live || !outputMatches() || w.output !== output ||
            w.normalWindow !== true || w.managed !== true || w.deleted !== false ||
            w.specialWindow !== false || w.popupWindow !== false || w.outline !== false ||
            w.resizeable !== true || w.fullScreen !== false || w.minimized !== false ||
            w.maximizeMode !== 0 || w.resize !== false || w.move !== false) { return false; }
        if (config.testOnly && (uuid(w) !== config.calibration.uuid ||
            String(w.resourceClass) !== config.calibration.application)) { return false; }
        if (!same(workspace.clientArea(KWin.MaximizeArea, w), config.output)) { return false; }
        var frame = w.frameGeometry;
        var client = w.clientGeometry;
        var min = w.minSize;
        var max = w.maxSize;
        if (!rect(frame) || !rect(client) || !min || !max ||
            !finite(min.width) || !finite(min.height) || !finite(max.width) || !finite(max.height) ||
            min.width < 0 || min.height < 0 || max.width < min.width || max.height < min.height) {
            return report(r, "invalid client constraints");
        }
        var dx = frame.width - client.width;
        var dy = frame.height - client.height;
        if (!finite(dx) || !finite(dy) || dx < 0 || dy < 0 || client.x < frame.x ||
            client.y < frame.y || client.x + client.width > frame.x + frame.width ||
            client.y + client.height > frame.y + frame.height) {
            return report(r, "invalid decoration extents");
        }
        var width = config.target.width - dx;
        var height = config.target.height - dy;
        if (width <= 0 || height <= 0 || width < min.width || height < min.height) {
            return report(r, "minimum client size plus decoration exceeds target");
        }
        if (width > max.width || height > max.height) {
            return report(r, "maximum client size below target");
        }
        return true;
    }
    function apply(r, token) {
        // Consume before assignment: recursive callbacks cannot reuse this request.
        r.pending = null;
        if (!token || r.blocked || r.window.tile !== token.tile ||
            !eligible(r) || !nativeRight(token.tile)) { return; }
        r.expected = config.target;
        // Actual geometry may still be target while a native half request is queued.
        // Every valid new token must overwrite that request exactly once.
        r.writing = true;
        try {
            r.window.frameGeometry = {
                x: config.target.x, y: config.target.y,
                width: config.target.width, height: config.target.height
            };
            log(uuid(r.window) + " frame requested: " + JSON.stringify(config.target));
        } catch (error) {
            r.expected = null;
            report(r, "frame assignment failed");
        } finally { r.writing = false; }
    }
    function attach(w) {
        if (records.some(function (r) { return r.window === w; })) { return; }
        var names = ["requestedTileChanged", "interactiveMoveResizeStarted",
            "interactiveMoveResizeFinished", "frameGeometryChanged", "fullScreenChanged",
            "minimizedChanged", "maximizedChanged", "maximizedAboutToChange", "outputChanged",
            "desktopsChanged", "activitiesChanged", "windowClassChanged", "closed"];
        if (!names.every(function (name) { return signal(w, name); })) {
            log("window API unavailable; window ignored"); return;
        }
        var alreadyInteracting = w.move !== false || w.resize !== false;
        var r = {window: w, live: true, lastTile: w.tile,
            phase: alreadyInteracting ? "unknown" : "idle", pending: null,
            expected: null, blocked: alreadyInteracting, writing: false, reported: {}};
        records.push(r);
        function cancelToken() {
            r.pending = null; r.expected = null;
        }
        function blockInteraction() {
            cancelToken();
            if (r.phase !== "idle") { r.blocked = true; }
        }
        w.interactiveMoveResizeStarted.connect(function () {
            var reentry = r.phase !== "idle";
            cancelToken();
            r.phase = w.move === true && w.resize === false ? "move" : "resize";
            // Finish has no cancellation argument: Right restoration and a genuine
            // None -> Right re-snap can be indistinguishable. Honor a new token.
            r.blocked = reentry;
        });
        w.requestedTileChanged.connect(function () {
            var tile = w.tile;
            if (tile === r.lastTile) { return; }
            r.lastTile = tile;
            r.pending = null; r.expected = null;
            if (!authorized || r.blocked || r.phase === "resize" || w.resize !== false ||
                !nativeRight(tile)) { return; }
            var token = {tile: tile};
            if (r.phase === "move") {
                // Own the phase even when KWin clears its flags before end-snap.
                // A new request during the move is consumed only at finish.
                r.pending = token;
            } else if (r.phase === "idle" && w.move === false && w.resize === false) { apply(r, token); }
        });
        w.interactiveMoveResizeFinished.connect(function () {
            var token = r.pending;
            var accept = r.phase === "move" && !r.blocked && token;
            r.phase = "idle"; r.pending = null;
            if (accept) { apply(r, token); }
            r.blocked = false;
        });
        w.frameGeometryChanged.connect(function () {
            // Observations only; never repair, retry or initiate a snap here.
            if (r.writing) { return; }
            if (r.pending && !same(w.frameGeometry, r.pending.tile.absoluteGeometry)) { cancelToken(); }
            if (r.expected && !same(w.frameGeometry, r.expected)) {
                r.expected = null;
                report(r, "competing geometry or client constraint; yielded");
            }
        });
        ["fullScreenChanged", "minimizedChanged", "maximizedChanged", "maximizedAboutToChange",
            "desktopsChanged", "activitiesChanged", "windowClassChanged"].forEach(function (name) {
            w[name].connect(cancelToken);
        });
        w.outputChanged.connect(blockInteraction);
        w.closed.connect(function () { blockInteraction(); r.live = false; });
    }
    try {
        if (!config || config.schema !== 1 || config.kwinVersion !== "6.7.3" ||
            typeof config.testOnly !== "boolean" || !rect(config.target) || !rect(config.output) ||
            config.output.name !== "eDP-1" || config.output.scale !== 1 ||
            !tuple(config.output, [0, 0, 1920, 1080]) || !tuple(config.target, [1440, 0, 480, 1080]) ||
            !config.calibration || typeof config.calibration.uuid !== "string" ||
            !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(config.calibration.uuid) ||
            typeof config.calibration.application !== "string" || !config.calibration.application.trim()) {
            log("missing or unsupported configuration; inert"); return;
        }
        if (typeof workspace.supportInformation !== "function" ||
            !/^KWin version:\s*6\.7\.3\s*$/m.test(workspace.supportInformation()) ||
            typeof workspace.windowList !== "function" || typeof workspace.clientArea !== "function" ||
            typeof workspace.rootTile !== "function" || typeof workspace.currentDesktopForScreen !== "function" ||
            typeof KWin === "undefined" || typeof KWin.MaximizeArea !== "number" ||
            !signal(workspace, "windowAdded") || !signal(workspace, "windowRemoved") ||
            !signal(workspace, "screensChanged")) { log("version/API guard failed; inert"); return; }
        if (!workspace.screens || workspace.screens.length !== 1) { log("output guard failed; inert"); return; }
        output = workspace.screens[0];
        var outputSignals = ["geometryChanged", "scaleChanged", "transformChanged", "currentModeChanged", "aboutToChange"];
        if (!outputSignals.every(function (name) { return signal(output, name); })) {
            log("output API guard failed; inert"); return;
        }
        authorized = true;
        if (!outputMatches()) { authorized = false; log("output guard failed; inert"); return; }
        outputSignals.forEach(function (name) { output[name].connect(invalidate); });
        workspace.screensChanged.connect(invalidate);
        workspace.windowAdded.connect(attach);
        workspace.windowRemoved.connect(function (w) {
            records.forEach(function (r) {
                if (r.window === w) { r.live = false; r.pending = null; r.expected = null; }
            });
            records = records.filter(function (r) { return r.window !== w; });
        });
        // Attach once; deliberately do not evaluate or resize initial tiled windows.
        workspace.windowList().forEach(attach);
        log("event handlers attached for KWin 6.7.3");
    } catch (error) { invalidate(); log("initialization failed; inert: " + error); }
}());
