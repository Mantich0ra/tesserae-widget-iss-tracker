// Plain-node self-check (no test framework in this repo).
// Run: node plugins/iss_tracker/tests/track_check.mjs
//
// splitTrack must break a ground track where it leaves one side of the
// map and re-enters on the other, closing each run at the exact edge;
// otherwise a line streaks across the whole map.
import assert from "node:assert/strict";
import { compass, orbitDash, relLon, resolveColour, splitTrack } from "../client.js";

assert.equal(relLon(170, 0), 170);
assert.equal(relLon(-170, 0), -170);
assert.equal(relLon(10, 90), -80);
assert.equal(relLon(-100, 90), 170);
assert.equal(relLon(180, 0), -180, "the seam itself maps to the left edge");

// Eastbound across the antimeridian with the map centred on 0.
const runs = splitTrack([[170, 0], [178, 2], [-176, 4], [-168, 6]], 0);
assert.equal(runs.length, 2, "one break at the seam");
assert.deepEqual(runs[0].at(-1)[0], 180, "first run ends on the right edge");
assert.deepEqual(runs[1][0][0], -180, "second run starts on the left edge");
const y = runs[0].at(-1)[1];
assert.ok(y > 2 && y < 4, "edge latitude is interpolated between the neighbours");
assert.equal(runs[1][0][1], y, "both sides meet at the same latitude");

// Same track centred on 180: it no longer crosses the edge at all.
assert.equal(splitTrack([[170, 0], [178, 2], [-176, 4], [-168, 6]], 180).length, 1);

// Westbound crossing of the edge when centred on 90 E (edge at -90).
const west = splitTrack([[-85, 10], [-95, 12]], 90);
assert.equal(west.length, 2);
assert.equal(west[0].at(-1)[0], -180);
assert.equal(west[1][0][0], 180);

const t = (_key, fallback) => fallback;
assert.equal(compass(0, t), "N");
assert.equal(compass(359, t), "N");
assert.equal(compass(225, t), "SW");
assert.equal(compass(-90, t), "W");

// Colour choices: theme tokens, a valid custom hex, and a bad hex falling back.
assert.deepEqual(resolveColour("accent-3", "", "accent-1"),
  { fill: "var(--accent-3)", on: "var(--on-accent)", edge: "var(--surface)" });
assert.equal(resolveColour("paper", "", "accent-1").edge, "var(--text-primary)",
  "a background-coloured shape gets a text-coloured outline");
assert.equal(resolveColour("custom", "#ffee00", "accent-1").on, "#262626", "dark glyph on a light custom colour");
assert.equal(resolveColour("custom", "#123", "accent-1").on, "#f7f7f2", "light glyph on a dark custom colour");
assert.equal(resolveColour("custom", "#ffffff", "accent-1").edge, "var(--text-primary)", "white gets a dark outline");
assert.equal(resolveColour("custom", "red", "accent-4").fill, "var(--accent-4)", "not a hex: fallback");
assert.equal(resolveColour(undefined, "", "accent-4").fill, "var(--accent-4)", "unset: fallback");

// Single-colour orbits: the first is solid, the rest each dash differently.
assert.equal(orbitDash(0, 4), "");
const dashes = [1, 2, 3, 4].map((i) => orbitDash(i, 4));
assert.equal(new Set(dashes).size, 4);

console.log("iss_tracker track_check: ok");
