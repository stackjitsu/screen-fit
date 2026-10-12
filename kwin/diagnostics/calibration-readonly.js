// Load as a uniquely named temporary script; this diagnostic only reads/logs.
// Native quickRootTile() is not Q_INVOKABLE in 6.7.3. A floating calibration
// window has no such reference: only the exact calibration's tile is inspected.
// Render an explicit {uuid, application} into a temporary copy; source stays inert.
(function () {
    "use strict";
    var calibration = /* SCREEN_FIT_DIAGNOSTIC_TARGET */ null;
    function emit(value) { console.log("screen-fit-calibration-readonly: " + JSON.stringify(value)); }
    if (!calibration || typeof calibration.uuid !== "string" ||
            !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(calibration.uuid) ||
            typeof calibration.application !== "string" || !calibration.application.trim()) {
        emit({error: "unconfigured diagnostic; supply an explicit calibration UUID/application"});
        return;
    }
    var id = calibration.uuid;
    var app = calibration.application;
    function rectangle(r) {
        if (!r) { return null; }
        var result = {};
        ["x", "y", "width", "height"].forEach(function (key) {
            result[key] = typeof r[key] === "number" && isFinite(r[key]) ? r[key] : null;
        });
        return result;
    }
    function size(s) {
        return s ? {width: isFinite(s.width) ? s.width : null, height: isFinite(s.height) ? s.height : null} : null;
    }
    function tile(t) {
        if (!t) { return null; }
        return {positionInLayout: t.positionInLayout, padding: t.padding,
            relativeGeometry: rectangle(t.relativeGeometry), absoluteGeometry: rectangle(t.absoluteGeometry),
            hasLayoutDirection: typeof t.layoutDirection !== "undefined", childCount: t.tiles ? t.tiles.length : null};
    }
    var windows = workspace.windowList();
    var matches = windows.filter(function (w) {
        return String(w.internalId).replace(/[{}]/g, "").toLowerCase() === id && String(w.resourceClass) === app;
    });
    if (matches.length !== 1) { emit({error: "exact calibration UUID/application match unavailable"}); return; }
    var w = matches[0];
    var presence = {};
    ["tile", "requestedTileChanged", "quickTileMode", "quickTileModeChanged", "frameGeometry",
        "clientGeometry", "minSize", "maxSize", "move", "resize", "maximizeMode", "resizeable",
        "interactiveMoveResizeStarted", "interactiveMoveResizeFinished", "frameGeometryChanged"].forEach(function (key) {
        presence[key] = typeof w[key];
    });
    var version = typeof workspace.supportInformation === "function" ?
        /^KWin version:\s*([^\r\n]+)$/m.exec(workspace.supportInformation()) : null;
    var current = w.tile;
    var parent = current && current.parent;
    var signalPresence = {};
    ["requestedTileChanged", "interactiveMoveResizeStarted", "interactiveMoveResizeFinished",
        "frameGeometryChanged"].forEach(function (key) {
        signalPresence[key] = !!(w[key] && typeof w[key].connect === "function");
    });
    emit({kwinVersion: version ? version[1].trim() : null, properties: presence, signals: signalPresence,
        workArea: typeof workspace.clientArea === "function" && typeof KWin !== "undefined" ?
            rectangle(workspace.clientArea(KWin.MaximizeArea, w)) : null,
        frame: rectangle(w.frameGeometry), client: rectangle(w.clientGeometry),
        minSize: size(w.minSize), maxSize: size(w.maxSize), currentTile: tile(current),
        output: w.output ? {name: w.output.name, geometry: rectangle(w.output.geometry),
            scale: w.output.devicePixelRatio, transformType: typeof w.output.transform,
            modeType: typeof w.output.currentMode} : null});
    emit({currentParent: tile(parent), currentTileIndex: parent && parent.tiles ? parent.tiles.indexOf(current) : null,
        siblings: parent && parent.tiles ? parent.tiles.map(tile) : [],
        nativeRootDiscovery: parent ? "matched calibration requested tile reference" : "unavailable without a native tiled reference",
        recommendation: parent ? null : "Human: left-snap only the exact matched calibration window, then rerun this read-only diagnostic."});
}());
