/* One-shot custom tile operation. No window/event hooks or persistent plugin. */
(function () {
    "use strict";
    var request = /* SCREEN_FIT_NATIVE_REQUEST */ null;
    var mutated = false;
    var roots = [];
    var progress = [];
    var stage = "preflight";

    function require(condition, message) {
        if (!condition) { throw new Error(message); }
    }
    function rect(g) {
        require(g && [g.x, g.y, g.width, g.height].every(function (n) {
            return typeof n === "number" && isFinite(n);
        }), "Missing public rectangle property");
        return {x: g.x, y: g.y, width: g.width, height: g.height};
    }
    function children(tile) {
        require(tile && tile.tiles && typeof tile.tiles.length === "number",
                "Missing public Tile.tiles list");
        return Array.prototype.slice.call(tile.tiles);
    }
    function snapshot(tile, depth) {
        require(depth < 32, "Tile tree is too deep");
        require(typeof tile.split === "function" && typeof tile.remove === "function",
                "Missing public CustomTile.split/remove functions; no changes made");
        require([0, 1, 2].indexOf(tile.layoutDirection) !== -1 &&
                typeof tile.padding === "number" && tile.minimumSize &&
                typeof tile.minimumSize.width === "number" &&
                typeof tile.minimumSize.height === "number",
                "Missing public writable tile properties");
        ["relativeGeometry", "layoutDirection", "padding", "minimumSize"].forEach(function (key) {
            var property = Object.getOwnPropertyDescriptor(tile, key);
            require(property && (property.writable === true || typeof property.set === "function"),
                    "Public tile property is not writable: " + key);
        });
        return {geometry: rect(tile.relativeGeometry), direction: tile.layoutDirection,
                padding: tile.padding,
                minimumSize: {width: tile.minimumSize.width, height: tile.minimumSize.height},
                children: children(tile).map(function (t) { return snapshot(t, depth + 1); })};
    }
    function equal(a, b) {
        if (typeof a === "number" && typeof b === "number") { return Math.abs(a - b) < 1e-8; }
        if (a === null || b === null || typeof a !== "object" || typeof b !== "object") {
            return a === b;
        }
        var keys = Object.keys(a);
        return keys.length === Object.keys(b).length && keys.every(function (k) {
            return Object.prototype.hasOwnProperty.call(b, k) && equal(a[k], b[k]);
        });
    }
    function clear(tile) {
        // Floating avoids linear-layout sibling expansion and automatic promotion.
        tile.layoutDirection = 0;
        var count = children(tile).length;
        while (children(tile).length) {
            var list = children(tile);
            list[list.length - 1].remove();
            require(children(tile).length === --count, "CustomTile.remove did not remove one child");
        }
    }
    function rebuild(tile, tree, isRoot) {
        clear(tile);
        tile.minimumSize = tree.minimumSize;
        tile.padding = tree.padding;
        tile.relativeGeometry = tree.geometry;
        require(equal(rect(tile.relativeGeometry), tree.geometry), "KWin rejected tile geometry");
        if (tree.children.length) {
            // A non-root split can create siblings instead of children. While
            // descending, keep at least two siblings under a Floating parent.
            // Horizontal then creates exactly two children on a non-root node.
            if (isRoot) {
                tile.split(0);
                tile.split(0);
            } else {
                tile.split(1);
                tile.layoutDirection = 0;
            }
            require(children(tile).length === 2, "Unexpected public split semantics");
            while (children(tile).length < tree.children.length) {
                children(tile)[children(tile).length - 1].split(0);
            }
            tree.children.forEach(function (node, i) { rebuild(children(tile)[i], node, false); });
            while (children(tile).length > tree.children.length) {
                children(tile)[children(tile).length - 1].remove();
            }
        }
        tile.layoutDirection = tree.direction;
        require(equal(snapshot(tile, 0), tree), "Rebuilt layout does not match requested tree");
    }
    function report(value) {
        callDBus(request.reporter, "/ScreenFit", "org.screenfit.NativeLayout", "Report",
                 JSON.stringify(value));
    }
    function restorePadding(tile, tree) {
        // Tile::setPadding propagates recursively: restore ancestors first,
        // then each descendant's exact original override.
        tile.padding = tree.padding;
        tree.children.forEach(function (node, i) { restorePadding(children(tile)[i], node); });
    }
    try {
        require(request && typeof workspace.rootTile === "function", "workspace.rootTile is unavailable");
        var screens = Array.prototype.slice.call(workspace.screens);
        var matches = screens.filter(function (o) { return o.name === request.output; });
        require(matches.length === 1, "Output missing or ambiguous in KWin: " + request.output);
        var output = matches[0];
        var geometry = rect(output.geometry);
        require(equal(geometry, request.geometry) && output.devicePixelRatio === request.scale,
                "KWin output geometry/scale changed since KScreen preflight");
        var desktops = Array.prototype.slice.call(workspace.desktops);
        require(desktops.length > 0, "No existing desktops");
        var before = desktops.map(function (desktop) {
            var root = workspace.rootTile(output, desktop);
            require(root && !root.parent && !root.canBeRemoved, "Not a custom root tile");
            roots.push(root);
            return {desktop: String(desktop.id), tree: snapshot(root, 0)};
        });
        var workAreas = roots.map(function (root) { return rect(root.absoluteGeometry); });
        if (request.requireFullArea) {
            require(workAreas.every(function (g) { return equal(g, geometry); }),
                    "Native tiles use a reduced work area (reserved panel/strut); enable panel auto-hide then retry");
        }
        if (request.operation === "write") {
            // Validate every target and the complete preflight snapshot BEFORE
            // touching any root; only selected desktop IDs are written on restore.
            require(equal(before, request.before), "Desktop/layout changed since preflight; rerun command");
            request.targets.forEach(function (entry) {
                var index = before.map(function (b) { return b.desktop; }).indexOf(entry.desktop);
                require(index !== -1, "Restore desktop is no longer present: " + entry.desktop);
                require(entry.tree && entry.tree.children, "Invalid target tree");
            });
            request.targets.forEach(function (entry) {
                var index = before.map(function (b) { return b.desktop; }).indexOf(entry.desktop);
                if (!equal(before[index].tree, entry.tree)) {
                    mutated = true;
                    stage = "mutation";
                    try {
                        rebuild(roots[index], entry.tree, true);
                        // Removal or direction-only changes do not emit layoutModified.
                        // Pulse the root to schedule native save, then restore all
                        // per-node padding overwritten by that recursive setter.
                        roots[index].padding = entry.tree.padding + 1;
                        restorePadding(roots[index], entry.tree);
                        var actual = snapshot(roots[index], 0);
                        require(equal(actual, entry.tree), "Post-mutation tree does not match target");
                        progress.push({desktop: entry.desktop, before: before[index].tree,
                                       tree: actual, outcome: "complete"});
                    } catch (failure) {
                        // Capture only this root, synchronously within our own
                        // mutation. Never claim a later, unrelated live snapshot.
                        try {
                            var partial = snapshot(roots[index], 0);
                            if (!equal(partial, before[index].tree)) {
                                progress.push({desktop: entry.desktop, before: before[index].tree,
                                               tree: partial, outcome: "partial"});
                            }
                        } catch (unreadable) { /* No proof: leave this root unclaimed. */ }
                        throw failure;
                    }
                }
            });
            request.targets.forEach(function (entry) {
                var index = before.map(function (b) { return b.desktop; }).indexOf(entry.desktop);
                require(equal(snapshot(roots[index], 0), entry.tree), "Final tree does not match target");
            });
        } else {
            require(request.operation === "snapshot", "Unknown operation");
        }
        report({ok: true, mutated: mutated, stage: stage, progress: progress,
                output: output.name, geometry: geometry,
                workAreas: workAreas,
                layouts: desktops.map(function (desktop, i) {
                    return {desktop: String(desktop.id), tree: snapshot(roots[i], 0)};
                })});
    } catch (error) {
        report({ok: false, mutated: mutated, stage: stage, progress: progress, error: String(error)});
    }
}());
