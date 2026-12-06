// iss_tracker, Spectra image archetype (.img-body).
//
// The hero is a world map: NASA's Blue Marble for the month, served by
// server.py already rolled so ``data.centre`` is the middle longitude.
// Over it, one ground-track line per upcoming orbit (accent-1 for the
// lap starting now, then accent-2, accent-3, accent-5, accent-6), the
// ISS as an accent-1 chip and the pinned place as a surface chip.
//
// Map, lines and chips share one projection computed in pixels from the
// hero's measured box ("cover": the map fills the box, cropping latitude
// on wide cells and longitude on narrow ones), so they always line up.
//
// The footer is chosen from measured room, not the size token, after the
// map has kept at least MAP_MIN_ASPECT worth of height:
//
//   none   map only; the next pass (or position) goes in the title bar.
//   line   one row: next pass, position, altitude, speed, dropping the
//          least important until the row fits.
//   cards  a stats row plus up to three pass cards, as many as fit.
//
// xs drops the title and draws only the orbit under way.

const ORBIT_ACCENTS = ["var(--accent-1)", "var(--accent-2)", "var(--accent-3)", "var(--accent-5)", "var(--accent-6)"];

// The station seen from above: the long truss, four solar-array wings
// either side, the pressurised modules across the middle. Phosphor has
// no satellite / space-station glyph, so this is drawn here.
const ISS_SVG = `<svg viewBox="0 0 32 32" aria-hidden="true">
  <rect x="1" y="14.8" width="30" height="2.4"/>
  <rect x="3" y="3" width="4.4" height="10.6"/><rect x="8.4" y="3" width="4.4" height="10.6"/>
  <rect x="3" y="18.4" width="4.4" height="10.6"/><rect x="8.4" y="18.4" width="4.4" height="10.6"/>
  <rect x="19.2" y="3" width="4.4" height="10.6"/><rect x="24.6" y="3" width="4.4" height="10.6"/>
  <rect x="19.2" y="18.4" width="4.4" height="10.6"/><rect x="24.6" y="18.4" width="4.4" height="10.6"/>
  <rect x="14.2" y="7.5" width="3.6" height="17"/>
  <rect x="13" y="10" width="6" height="2.6"/>
</svg>`;

// A classic map pin: its tip marks the place. Drawn here so it can be a
// solid shape with a surface-coloured outline; Phosphor's map-pin is an
// outline glyph, and its fill weight is off-limits on Spectra panels.
const PIN_SVG = `<svg viewBox="-1.5 -1.5 27 35" aria-hidden="true">
  <path class="body" d="M12 1C5.9 1 1 5.9 1 12c0 8.3 11 19 11 19s11-10.7 11-19C23 5.9 18.1 1 12 1z"/>
  <circle class="dot" cx="12" cy="12" r="4.4"/>
</svg>`;
// Where the tip sits within that viewBox, as a fraction of its height.
const PIN_TIP_Y = (31 + 1.5) / 35;

// Colour choices from the cell options. Theme colours are Spectra tokens,
// so they follow the dashboard theme and map cleanly onto panel inks.
// ``on`` is legible on top of the fill; ``edge`` is the outline that
// separates the shape from the map.
const THEME_COLOURS = {
  "accent-1": ["var(--accent-1)", "var(--on-accent)"],
  "accent-2": ["var(--accent-2)", "var(--on-accent)"],
  "accent-3": ["var(--accent-3)", "var(--on-accent)"],
  "accent-4": ["var(--accent-4)", "var(--on-accent)"],
  "accent-5": ["var(--accent-5)", "var(--on-accent)"],
  "accent-6": ["var(--accent-6)", "var(--on-accent)"],
  ink: ["var(--text-primary)", "var(--surface)"],
  paper: ["var(--surface)", "var(--text-primary)"],
};

// Relative luminance of a #rgb / #rrggbb colour, 0..1.
function luminance(hex) {
  let h = hex.slice(1);
  if (h.length === 3) h = [...h].map((c) => c + c).join("");
  const [r, g, b] = [0, 2, 4].map((i) => {
    const c = parseInt(h.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function resolveColour(choice, custom, fallback) {
  if (choice === "custom") {
    const hex = String(custom || "").trim();
    if (/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(hex)) {
      // A user-picked colour is data, not theme, so the glyph on top of
      // it is picked for contrast against that colour. These two greys
      // are the only literal colours in the widget (the documented
      // data-identity case): Spectra has no theme-independent ink, and
      // --text-primary flips in dark themes. Near-black / near-white,
      // never pure, which ghosts on e-ink.
      // A very light colour gets a dark outline, or it vanishes into
      // its own halo (and dashed lines lose their gaps).
      const L = luminance(hex);
      return {
        fill: hex,
        on: L > 0.4 ? "#262626" : "#f7f7f2",
        edge: L > 0.6 ? "var(--text-primary)" : "var(--surface)",
      };
    }
    choice = fallback;
  }
  const [fill, on] = THEME_COLOURS[choice] || THEME_COLOURS[fallback];
  return { fill, on, edge: choice === "paper" ? "var(--text-primary)" : "var(--surface)" };
}

// Dash pattern for orbit ``i`` in single-colour mode, scaled to the line
// width so the rhythm reads the same at every size. Orbit 0 stays solid.
export function orbitDash(i, w) {
  const d = (...k) => k.map((v) => (v * w).toFixed(1)).join(" ");
  if (i <= 0) return "";
  return [d(3, 1.8), d(1.2, 1.8), d(0.01, 2), d(4, 1.5, 0.01, 1.5)][i - 1] ?? d(2, 2);
}

const COMPASS_KEYS = [
  ["dir_n", "N"], ["dir_ne", "NE"], ["dir_e", "E"], ["dir_se", "SE"],
  ["dir_s", "S"], ["dir_sw", "SW"], ["dir_w", "W"], ["dir_nw", "NW"],
];

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// Longitude relative to the map's centre, in [-180, 180).
export function relLon(lon, centre) {
  return ((((lon - centre) % 360) + 540) % 360) - 180;
}

// Split a ground track into drawable runs in map degrees (x = longitude
// relative to centre, y = latitude). Where the track crosses the map's
// left/right edge, the run is closed at the edge and the next one opens
// on the opposite edge at the interpolated latitude, so no line streaks
// across the whole map.
export function splitTrack(points, centre) {
  const runs = [];
  let run = [];
  let prev = null;
  for (const [lon, lat] of points) {
    const x = relLon(lon, centre);
    if (prev) {
      const dx = x - prev[0];
      if (Math.abs(dx) > 180) {
        // Unwrapped position of this point on the far side of the edge.
        const xu = dx > 0 ? x - 360 : x + 360;
        const edge = dx > 0 ? -180 : 180;
        const f = (edge - prev[0]) / (xu - prev[0]);
        const yEdge = prev[1] + f * (lat - prev[1]);
        run.push([edge, yEdge]);
        if (run.length > 1) runs.push(run);
        run = [[-edge, yEdge]];
      }
    }
    run.push([x, lat]);
    prev = [x, lat];
  }
  if (run.length > 1) runs.push(run);
  return runs;
}

export function compass(az, t) {
  const [key, fallback] = COMPASS_KEYS[Math.round((((az % 360) + 360) % 360) / 45) % 8];
  return t(key, fallback);
}

function safeFormat(locale, opts, tz) {
  try {
    return new Intl.DateTimeFormat(locale, tz ? { ...opts, timeZone: tz } : opts);
  } catch {
    return new Intl.DateTimeFormat(locale, opts);
  }
}

// The map may be cropped to +/-60 deg latitude (3 : 1) before
// the footer loses room: the ISS never goes past 51.6 deg, so the polar
// strips are the cheapest pixels in the cell. Wider than that the map
// keeps its height and the footer gets less.
const MAP_MIN_ASPECT = 3;

const STYLE = `
  :host { font-family: inherit; }
  .iss-map { position: relative; display: block; isolation: isolate; }
  .iss-map > img { position: absolute; max-width: none; object-fit: fill; }
  .iss-tracks { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }
  .iss-tracks polyline { fill: none; stroke-linecap: round; stroke-linejoin: round; }
  .iss-tracks .halo { stroke: var(--surface); }
  .iss-mark {
    position: absolute;
    transform: translate(-50%, -50%);
    display: grid;
    place-items: center;
    border-radius: var(--pill-radius, var(--radius-0));
    /* A solid surface ring, like the halo under each track: keeps the
       chip readable over ocean and desert alike once dithered. */
    box-shadow: 0 0 0 var(--stroke-2) var(--iss-edge, var(--surface));
  }
  .iss-mark { background: var(--iss-fill, var(--accent-1)); color: var(--iss-on, var(--on-accent)); z-index: 2; }
  .iss-mark svg { width: 80%; height: 80%; fill: currentColor; display: block; }
  .iss-pin { position: absolute; z-index: 1; display: block; }
  .iss-pin svg { width: 100%; height: 100%; display: block; overflow: visible; }
  .iss-pin .body { fill: var(--pin-fill, var(--accent-4)); stroke: var(--pin-edge, var(--surface)); stroke-width: 2.4; paint-order: stroke; }
  .iss-pin .dot { fill: var(--pin-edge, var(--surface)); }
  .iss-note {
    position: absolute; left: var(--space-2); top: var(--space-2);
    font-size: var(--fs-caption); font-weight: var(--fw-bold); color: var(--text-muted);
  }

  /* Tank chips: a little fill gauge beside the percentage. */
  .iss-lvl {
    position: relative; display: inline-block; flex: 0 0 auto;
    width: 0.5em; height: 1em; background: var(--surface-sunken);
  }
  .iss-chip .iss-lvl { background: var(--surface); }
  .iss-lvl > span { position: absolute; left: 0; right: 0; bottom: 0; background: var(--accent-4); }
  .iss-lvl.is-high > span { background: var(--accent-2); }

  /* Full map: the map is the whole cell; a small row of solid chips
     sits in the bottom-left corner. */
  .w.iss-full .w-body { gap: 0; }
  .w.iss-full .iss-map { border-radius: 0; }
  .iss-overlay {
    position: absolute; z-index: 3;
    left: var(--space-2); bottom: var(--space-2);
    max-width: calc(100% - 2 * var(--space-2));
  }
  /* Small on purpose: the map is the content here. */
  .iss-overlay .iss-row { font-size: clamp(11px, 3.2cqmin, 16px); gap: 0.35em; }
  .iss-overlay .iss-chip, .iss-overlay .iss-next { padding: 0.25em 0.5em; }
  .iss-overlay .iss-next .v { font-size: 1em; }
  .iss-overlay .iss-next .k { font-weight: var(--fw-semi); color: var(--text-secondary); }
  .iss-overlay .iss-chip { background: var(--surface); }
  .iss-overlay .iss-chip .iss-lvl { background: var(--surface-sunken); }
  .iss-overlay .iss-next { margin-left: 0; }
  .iss-overlay .iss-now-time { font-weight: var(--fw-black); }

  /* Footer: built after measuring, so it only holds what fits. */
  .iss-foot { flex: 0 0 auto; gap: var(--space-2); min-width: 0; }
  .iss-foot:empty { display: none; }
  .iss-row {
    display: flex; flex-wrap: nowrap; align-items: center;
    gap: var(--space-2); min-width: 0; overflow: hidden;
    font-size: var(--fs-label);
  }
  .iss-chip {
    display: inline-flex; align-items: center; gap: 0.4em; flex: 0 0 auto;
    padding: var(--space-1) var(--space-2);
    background: var(--surface-sunken);
    border-radius: var(--pill-radius, var(--radius-0));
    font-weight: var(--fw-bold); font-variant-numeric: tabular-nums; white-space: nowrap;
  }
  .iss-chip .ph-bold { color: var(--text-secondary); font-size: 1.05em; }
  .iss-next {
    display: inline-flex; align-items: baseline; gap: var(--space-2); flex: 0 0 auto;
    margin-left: auto;
    padding: var(--space-1) var(--space-2);
    background: var(--accent-2-soft);
    border-radius: var(--pill-radius, var(--radius-0));
    white-space: nowrap;
  }
  .iss-next > .ph-bold { color: var(--accent-2); font-size: 1.2em; align-self: center; }
  .iss-next.is-now { background: var(--accent-1-soft); }
  .iss-next.is-now > .ph-bold { color: var(--accent-1); }
  .iss-next .v { font-size: 1.15em; font-weight: var(--fw-black); font-variant-numeric: tabular-nums; }
  .iss-next .s { font-weight: var(--fw-semi); color: var(--text-secondary); }
  .iss-row .iss-chip:first-child { margin-left: 0; }
  .iss-row > .only { margin: 0 auto; }
  .iss-credit {
    flex: 0 0 auto; margin-left: auto;
    font-size: var(--fs-caption); font-weight: var(--fw-semi); color: var(--text-muted); white-space: nowrap;
  }

  .iss-cards { display: grid; gap: var(--space-2); }
  .iss-pass {
    display: flex; flex-direction: column; gap: 0.1em; min-width: 0;
    padding: var(--space-2) var(--space-3);
    background: var(--surface-sunken);
    border-radius: var(--pill-radius, var(--radius-0));
  }
  .iss-pass.is-next { background: var(--accent-2-soft); }
  .iss-pass.is-now { background: var(--accent-1-soft); }
  .iss-pass .k {
    font-size: var(--fs-caption); font-weight: var(--fw-bold);
    letter-spacing: var(--ls-label); text-transform: var(--label-transform, uppercase);
    color: var(--text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .iss-pass .k .ph-bold { color: var(--accent-3); }
  .iss-pass .v {
    font-size: var(--fs-lead); font-weight: var(--fw-black); line-height: var(--lh-tight);
    font-variant-numeric: tabular-nums; white-space: nowrap;
  }
  .iss-pass .s {
    font-size: var(--fs-caption); font-weight: var(--fw-semi); color: var(--text-secondary);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  .iss-legend { display: inline-flex; gap: var(--space-3); align-items: center; }
  .iss-key {
    display: inline-flex; align-items: center; gap: 0.4em;
    font-variant-numeric: tabular-nums; white-space: nowrap;
  }
  .iss-key .sw { width: 1.6em; height: 0.5em; display: inline-block; overflow: visible; }
`;

export default async function render(shadow, ctx) {
  const opt = ctx?.cell?.options || {};
  const data = ctx?.data ?? {};
  const t = ctx?.t || ((key, fallback) => fallback ?? key);
  const locale = ctx?.locale || "en";
  const size = ctx?.cell?.size || "md";
  const SHEET = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;

  if (data.error || !data.iss) {
    shadow.innerHTML = `${SHEET}
      <div class="w" data-widget="iss_tracker">
        <div class="w-title"><i class="ph-bold ph-warning-circle" style="color:var(--accent-1)"></i><h3>${escapeHtml(t("title", "ISS"))}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error || t("no_data", "No ISS data yet."))}</p></div>
      </div>`;
    return;
  }

  // ---- formatting ----
  const iss = data.iss;
  const tz = data.tz || undefined;
  const imperial = data.units === "imperial";
  const nf = (v, digits = 0) => new Intl.NumberFormat(locale, { maximumFractionDigits: digits }).format(v);
  const hhmm = safeFormat(locale, { hour: "2-digit", minute: "2-digit" }, tz);
  const dayKey = safeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit" }, tz);
  const wkday = safeFormat(locale, { weekday: "short" }, tz);
  const nowMs = (data.now || Date.now() / 1000) * 1000;
  // "21:14" today, "Tue 21:14" on any other day.
  const when = (ts) => {
    const d = new Date(ts * 1000);
    const time = hhmm.format(d);
    return dayKey.format(d) === dayKey.format(new Date(nowMs)) ? time : `${wkday.format(d)} ${time}`;
  };
  const latLon = (la, lo) =>
    `${nf(Math.abs(la), 1)}°${la >= 0 ? t("dir_n", "N") : t("dir_s", "S")} ${nf(Math.abs(lo), 1)}°${lo >= 0 ? t("dir_e", "E") : t("dir_w", "W")}`;
  const altText = imperial ? `${nf(iss.alt_km * 0.621371)} mi` : `${nf(iss.alt_km)} km`;
  const speedText = imperial ? `${nf(iss.speed_kmh * 0.621371)} mph` : `${nf(iss.speed_kmh)} km/h`;

  const place = data.place || null;
  const passes = Array.isArray(data.passes) ? data.passes : null;
  const next = passes && passes.length ? passes[0] : null;
  const noPassText = data.passes_mode === "visible"
    ? t("no_visible_pass", "No visible pass on file")
    : t("no_pass", "No pass on file");
  const passLabel = (p) => (p.under_way ? t("overhead_now", "Overhead now") : when(p.rise));
  const passMinutes = (p) => Math.max(1, Math.round((p.set - Math.max(p.rise, nowMs / 1000)) / 60));
  const passShort = (p) => `${nf(passMinutes(p))} ${t("min", "min")} · ${nf(p.max_el)}°`;
  const passLong = (p) => `${passShort(p)} · ${compass(p.rise_az, t)}→${compass(p.set_az, t)}`;

  const orbits = Array.isArray(data.orbits) ? data.orbits.slice(0, size === "xs" ? 1 : 5) : [];

  // ---- look options ----
  const issC = resolveColour(opt.iss_colour, opt.iss_colour_custom, "accent-1");
  const pinC = resolveColour(opt.pin_colour, opt.pin_colour_custom, "accent-4");
  const singleLine = opt.line_colours === "single";
  const lineC = resolveColour(opt.line_colour, opt.line_colour_custom, "accent-1");
  const orbitStroke = (i) => (singleLine ? lineC.fill : ORBIT_ACCENTS[i]);
  const orbitHalo = singleLine ? lineC.edge : "var(--surface)";
  const zoom = Math.max(1, Math.min(8, Number(opt.zoom) || 1));

  // ---- footer pieces (data-prio: higher numbers are dropped first) ----
  const chip = (icon, text, prio) =>
    `<span class="iss-chip" data-prio="${prio}"><i class="ph-bold ${icon}"></i><span>${escapeHtml(text)}</span></span>`;
  const nextChip = (prio) => {
    if (!passes) return "";
    if (!next) return chip("ph-moon-stars", noPassText, prio);
    return `
      <span class="iss-next ${next.under_way ? "is-now" : ""}" data-prio="${prio}">
        <i class="ph-bold ${next.visible ? "ph-eye" : "ph-clock"}"></i>
        <span class="v">${escapeHtml(passLabel(next))}</span>
        <span class="s">${escapeHtml(passShort(next))}</span>
      </span>`;
  };
  // Full map's pass chip: just "Pass 12:14", so it can't be read as the time.
  const overlayPass = (prio) => {
    if (!passes) return "";
    if (!next) return chip("ph-moon-stars", noPassText, prio);
    return `<span class="iss-next ${next.under_way ? "is-now" : ""}" data-prio="${prio}">
      <i class="ph-bold ${next.visible ? "ph-eye" : "ph-clock"}"></i>
      <span class="k">${escapeHtml(t("pass", "Pass"))}</span>
      <span class="v">${escapeHtml(passLabel(next))}</span></span>`;
  };

  // Toilet tanks (opt-in): the urine tank the toilet drains into, and
  // the waste-water tank, each with a small fill gauge.
  const tanks = data.tanks || null;
  const tankChip = (icon, pct, title, prio) => {
    if (pct == null) return "";
    const v = Math.max(0, Math.min(100, Number(pct)));
    return `<span class="iss-chip" data-prio="${prio}" title="${escapeHtml(title)}">
      <i class="ph-bold ${icon}"></i>
      <span class="iss-lvl ${v >= 80 ? "is-high" : ""}"><span style="height:${v}%"></span></span>
      <span>${escapeHtml(nf(v))}%</span></span>`;
  };
  const tankChips = (toiletPrio, wastePrio) => tanks
    ? tankChip("ph-toilet", tanks.urine, t("toilet_tank", "Toilet (urine tank)"), toiletPrio)
      + tankChip("ph-drop-half", tanks.waste, t("waste_tank", "Waste-water tank"), wastePrio)
    : "";
  // Priorities, lowest kept longest: next pass 0, toilet 1, position 2,
  // altitude 3, waste water 4, speed 5, credit 6.
  const statChips = () => `
    ${chip("ph-crosshair", latLon(iss.lat, iss.lon), 2)}
    ${chip("ph-arrow-line-up", altText, 3)}
    ${chip("ph-gauge", speedText, 5)}
    ${tankChips(1, 4)}`;
  const passCard = (p, i) => `
    <div class="iss-pass ${i === 0 ? "is-next" : ""} ${p.under_way ? "is-now" : ""}">
      <span class="k">${escapeHtml(i === 0 ? t("next_pass", "Next pass") : t("then", "Then"))}${
        p.visible ? ` <i class="ph-bold ph-eye"></i> ${escapeHtml(t("visible", "Visible"))}` : ""}</span>
      <span class="v">${escapeHtml(passLabel(p))}</span>
      <span class="s">${escapeHtml(passLong(p))}</span>
    </div>`;
  const legend = orbits.length > 1
    ? `<span class="iss-legend">${orbits.map((o, i) => `
        <span class="iss-key"><svg class="sw" viewBox="0 0 32 10" aria-hidden="true">${
          // One-colour lines carry the same outline as on the map, so a
          // light colour still shows against the title bar.
          singleLine ? `<line x1="2" y1="5" x2="30" y2="5" stroke-width="7" stroke-linecap="round" style="stroke:${orbitHalo}"/>` : ""
        }<line x1="2" y1="5" x2="30" y2="5"
          stroke-width="4" stroke-linecap="round" style="stroke:${orbitStroke(i)}" stroke-dasharray="${singleLine ? orbitDash(i, 4) : ""}"/></svg>${
          escapeHtml(i === 0 ? t("now", "Now") : hhmm.format(new Date(o.start * 1000)))
        }</span>`).join("")}</span>`
    : "";

  // ---- shell: title, map, empty footer ----
  const full = opt.layout === "full";
  const showTitle = size !== "xs" && !full;
  shadow.innerHTML = `${SHEET}
    <style>${STYLE}</style>
    <div class="w size-${escapeHtml(size)} ${full ? "is-bleed iss-full" : ""}" data-widget="iss_tracker">
      ${showTitle ? `
        <div class="w-title">
          <i class="ph-bold ph-globe-hemisphere-west" style="color:var(--accent-4)"></i>
          <h3>${escapeHtml(t("title", "ISS"))}</h3>
          <span class="w-title-meta"></span>
        </div>` : ""}
      <div class="w-body img-body">
        <div class="img-hero iss-map">
          ${data.map_url ? "" : `<span class="iss-note">${escapeHtml(t("map_loading", "Fetching NASA's map…"))}</span>`}
          <svg class="iss-tracks" aria-hidden="true"></svg>
          ${place ? `<div class="iss-pin">${PIN_SVG}</div>` : ""}
          <div class="iss-mark" title="ISS">${ISS_SVG}</div>
          ${full ? `<div class="iss-overlay"><div class="iss-row">
            <span class="iss-chip iss-now-time" data-prio="0">${escapeHtml(hhmm.format(new Date(nowMs)))}</span>
            ${chip("ph-crosshair", latLon(iss.lat, iss.lon), 1)}
            ${overlayPass(2)}
            ${tankChips(3, 4)}
          </div></div>` : ""}
        </div>
        ${full ? "" : `<div class="img-meta iss-foot"></div>`}
      </div>
    </div>`;

  // The shadow root's stylesheet loads asynchronously; measuring before
  // it applies gives the unstyled box and every mark lands in the wrong
  // place. The renderer awaits this function, so waiting here is safe.
  const link = shadow.querySelector('link[rel="stylesheet"]');
  if (link && !link.sheet) {
    await new Promise((resolve) => {
      link.addEventListener("load", resolve, { once: true });
      link.addEventListener("error", resolve, { once: true });
    });
  }
  if (document.fonts?.ready) await document.fonts.ready;
  const body = shadow.querySelector(".w-body");
  const hero = shadow.querySelector(".iss-map");
  const foot = shadow.querySelector(".iss-foot");
  const titleMeta = shadow.querySelector(".w-title-meta");
  if (!body || !body.isConnected) return; // re-rendered meanwhile

  // ---- choose the footer from the room the map leaves ----
  // The layout is picked from measured space, not the size token: an
  // 800x480 panel and a 1200x800 one are both "lg" but have very
  // different room once the type (which tops out at 28px) is laid out.
  const bs = getComputedStyle(body);
  const em = parseFloat(bs.fontSize) || 16;
  const BW = body.clientWidth;
  const BH = body.clientHeight;
  const gap = parseFloat(bs.rowGap) || 0;
  const mapNeed = BW / MAP_MIN_ASPECT;
  // The map keeps its 3 : 1 height and, on narrow cells where that is
  // little, at least half the body: it is the widget's hero.
  const mapOk = () => hero.clientHeight >= Math.max(mapNeed, BH * 0.5) - 1;

  // Drop the highest-priority-number pieces until the row fits its width.
  const fitRow = (row) => {
    const items = [...row.querySelectorAll("[data-prio]")].sort((a, b) => b.dataset.prio - a.dataset.prio);
    for (const el of items) {
      if (row.scrollWidth <= row.clientWidth + 1) break;
      if (items.filter((x) => x.isConnected).length <= 1) break;
      el.remove();
    }
    if (row.querySelectorAll("[data-prio]").length === 1) row.firstElementChild?.classList.add("only");
  };

  let tier = "none";
  if (full) {
    tier = "full";
    fitRow(shadow.querySelector(".iss-overlay .iss-row"));
  } else if (BH - gap - mapNeed >= 1.2 * em) {
    // Each footer is tried and kept only if the map still gets its height.
    // Plenty of room and passes to show: stats line + pass cards.
    if (passes && passes.length && BH - gap - mapNeed >= 6 * em) {
      const cols = Math.max(1, Math.min(3, Math.floor(BW / (8.5 * em))));
      foot.innerHTML = `
        <div class="iss-row">${statChips()}
          <span class="iss-credit" data-prio="6">${escapeHtml(t("credit", "NASA Blue Marble · JSC"))}</span>
        </div>
        <div class="iss-cards" style="grid-template-columns:repeat(${cols}, minmax(0, 1fr))">
          ${passes.slice(0, 3).map(passCard).join("")}
        </div>`;
      fitRow(foot.querySelector(".iss-row"));
      // Cards beyond what fits beside each other or above the map's
      // minimum height are dropped, last first.
      const cards = [...foot.querySelectorAll(".iss-pass")];
      while (cards.length > cols) cards.pop().remove();
      while (cards.length > 1 && !mapOk()) cards.pop().remove();
      if (mapOk()) tier = "cards";
    }
    if (tier !== "cards") {
      // One line: next pass first to stay, then position, altitude, speed.
      foot.innerHTML = `<div class="iss-row">${statChips()}${nextChip(0)}</div>`;
      fitRow(foot.querySelector(".iss-row"));
      tier = mapOk() ? "line" : "none";
    }
  }
  if (tier === "none" && foot) foot.innerHTML = "";

  // ---- title meta: the orbit key when there is room, else the pass ----
  if (titleMeta) {
    if (tier === "none") {
      titleMeta.textContent = next
        ? `${t("next_pass", "Next pass")} ${passLabel(next)}`
        : latLon(iss.lat, iss.lon);
    } else if (legend && BW >= 20 * em) {
      titleMeta.innerHTML = legend;
    } else {
      titleMeta.textContent = `${t("as_of", "as of")} ${hhmm.format(new Date(nowMs))}`;
    }
  }

  // ---- project onto the measured hero ----
  const W = hero.clientWidth || BW || 400;
  const H = hero.clientHeight || Math.round(W / 2);
  const LAT = Number(data.map_lat) || 80;
  const centre = Number(data.centre) || 0;
  // "Cover" scale for the whole map, times the zoom. Horizontally the
  // server already put ``centre`` in the middle; vertically a zoomed map
  // centres on ``centre_lat``, held back from the map's top and bottom
  // edges so no empty band shows. Unzoomed it stays on the equator.
  const s = Math.max(W / 360, H / (2 * LAT)) * zoom;
  const mw = 360 * s;
  const mh = 2 * LAT * s;
  const halfLat = H / 2 / s;
  const cy = zoom > 1
    ? Math.max(-LAT + halfLat, Math.min(LAT - halfLat, Number(data.centre_lat) || 0))
    : 0;
  const ox = W / 2 - 180 * s;
  const oy = H / 2 - (LAT - cy) * s;
  const px = (x, lat) => [W / 2 + x * s, H / 2 - (lat - cy) * s];

  // The picture's request width depends on the measured box, so it is
  // made here rather than in the markup; the renderer waits for it as
  // for any <img> in the cell.
  if (data.map_url) {
    const img = document.createElement("img");
    img.alt = t("map_alt", "NASA Blue Marble world map");
    img.src = `${data.map_url}&w=${Math.ceil(mw)}`;
    Object.assign(img.style, {
      left: `${ox.toFixed(1)}px`, top: `${oy.toFixed(1)}px`,
      width: `${mw.toFixed(1)}px`, height: `${mh.toFixed(1)}px`,
    });
    hero.prepend(img);
  }

  const short = Math.min(W, H);
  const lw = Math.max(3, Math.min(7, Math.round(short / 60)));
  const lines = [];
  // Later orbits first so the lap starting now paints on top.
  for (let i = orbits.length - 1; i >= 0; i--) {
    const w = i === 0 ? lw : Math.max(3, lw - 1);
    for (const run of splitTrack(orbits[i].points || [], centre)) {
      const pts = run.map(([x, lat]) => px(x, lat).map((v) => v.toFixed(1)).join(",")).join(" ");
      lines.push(`<polyline class="halo" points="${pts}" stroke-width="${w + 4}" style="stroke:${orbitHalo}"/>`);
      const dash = singleLine && i > 0 ? ` stroke-dasharray="${orbitDash(i, w)}"` : "";
      lines.push(`<polyline points="${pts}" stroke-width="${w}"${dash} style="stroke:${orbitStroke(i)}"/>`);
    }
  }
  const svg = hero.querySelector(".iss-tracks");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = lines.join("");

  const chipPx = Math.max(22, Math.min(64, Math.round(short * 0.15)));
  const placeAt = (el, lon, lat, sizePx) => {
    const [x, y] = px(relLon(lon, centre), lat);
    Object.assign(el.style, {
      left: `${x.toFixed(1)}px`, top: `${y.toFixed(1)}px`,
      width: `${sizePx}px`, height: `${sizePx}px`, fontSize: `${sizePx}px`,
    });
  };
  const mark = hero.querySelector(".iss-mark");
  placeAt(mark, iss.lon, iss.lat, chipPx);
  mark.style.setProperty("--iss-fill", issC.fill);
  mark.style.setProperty("--iss-on", issC.on);
  mark.style.setProperty("--iss-edge", issC.edge);
  const pinEl = hero.querySelector(".iss-pin");
  if (pinEl && place) {
    pinEl.style.setProperty("--pin-fill", pinC.fill);
    // Outline and dot: the background colour, or the text colour when
    // the pin itself is background-coloured.
    pinEl.style.setProperty("--pin-edge", pinC.edge);
    // The pin hangs above its point: the tip, not the centre, marks the place.
    const pw = Math.max(18, Math.round(chipPx * 0.7));
    const [x, y] = px(relLon(place.lon, centre), place.lat);
    Object.assign(pinEl.style, {
      left: `${(x - pw / 2).toFixed(1)}px`,
      top: `${(y - pw * (35 / 27) * PIN_TIP_Y).toFixed(1)}px`,
      width: `${pw}px`, height: `${(pw * 35 / 27).toFixed(1)}px`,
    });
  }
}
