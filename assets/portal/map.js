// The full-screen offline map viewer, used by the maps shelf.
"use strict";
const $ = (id) => document.getElementById(id);
let currentMap = null;

function openMap(moduleId, moduleName, format, bounds, maxzoom) {
  $("map-title").innerText = moduleName;
  $("map-overlay").style.display = "flex";
  if (currentMap) currentMap.remove();
  // Fire-and-forget - aggregate "was this opened" usage count, the
  // only signal maps have no server page load to record it from.
  fetch(`/api/track-open/${encodeURIComponent(moduleId)}`, { method: "POST" }).catch(() => {});

  // Fall back to a wide world view only for older modules added
  // manually before /api/modules started reporting real mbtiles
  // bounds - every curated download has real bounds and fitBounds()s
  // straight to its own coverage instead.
  let startCenter = [10, 50];
  let startZoom = 4;

  const safeId = encodeURIComponent(moduleId);
  const baseUrl = window.location.origin;

  let styleObj;
  if (format === "vector" || format === "pbf") {
    // Shared between the "roads" and "roads-tunnel" layers below - split
    // into two layers (rather than one layer with a data-driven
    // line-dasharray) because MapLibre's style spec only allows
    // line-dasharray to vary by zoom, not by feature property; confirmed
    // live via a real "data expressions not supported" console error
    // when it was first tried as a single case() expression.
    const ROAD_LINE_COLOR = [
      "match", ["get", "kind_detail"],
      ["motorway", "motorway_link"], "#f2a65a",
      ["trunk", "trunk_link"], "#f5b878",
      ["primary", "primary_link"], "#ffffff",
      ["secondary", "secondary_link"], "#ffffff",
      ["tertiary", "tertiary_link"], "#ffffff",
      ["residential", "unclassified", "living_street"], "#fbfaf7",
      ["service"], "#f0ede6",
      ["pedestrian", "footway", "cycleway", "path", "steps", "track"], "#c9c3b6",
      ["rail"], "#a8a49b",
      "#ffffff",
    ];
    const ROAD_LINE_WIDTH = [
      "interpolate", ["linear"], ["zoom"],
      8, ["match", ["get", "kind_detail"], ["motorway", "motorway_link", "trunk", "trunk_link"], 1.4, 0.3],
      13, ["match", ["get", "kind_detail"],
            ["motorway", "motorway_link", "trunk", "trunk_link"], 3.2,
            ["primary", "primary_link", "secondary", "secondary_link"], 2,
            ["tertiary", "tertiary_link", "residential", "unclassified", "living_street"], 1.3,
            ["pedestrian", "footway", "cycleway", "path", "steps", "track", "rail"], 0.9,
            0.6],
      17, ["match", ["get", "kind_detail"],
            ["motorway", "motorway_link", "trunk", "trunk_link"], 9,
            ["primary", "primary_link", "secondary", "secondary_link"], 6,
            ["tertiary", "tertiary_link", "residential", "unclassified", "living_street"], 4,
            ["pedestrian", "footway", "cycleway", "path", "steps", "track", "rail"], 2.5,
            1.5],
    ];

    styleObj = {
      version: 8,
      // Vendored locally (assets/portal/vendor/fonts/) same as MapLibre's own
      // JS/CSS - MapLibre fills in {fontstack}/{range} itself, only ${baseUrl}
      // is a real JS interpolation here.
      glyphs: `${baseUrl}/static/vendor/fonts/{fontstack}/{range}.pbf`,
      // maxzoom tells MapLibre exactly how deep this module's real data
      // goes, so zooming in further reuses (upscales) the deepest tile
      // it has instead of requesting tiles that don't exist - without
      // it MapLibre assumes data exists all the way to z22, those
      // requests 404, and the result is a real blank gap right where a
      // student zoomed in to see street/POI detail, not just a coarser
      // view. Falls back to 15 (the live Protomaps build's own actual
      // maximum, confirmed via its header) for modules installed
      // before /api/modules started reporting a real per-module value.
      sources: { "offline-vector": {
        type: "vector",
        tiles: [`${baseUrl}/tiles/${safeId}/{z}/{x}/{y}.pbf`],
        maxzoom: Number.isFinite(maxzoom) ? maxzoom : 15,
      } },
      // Every source-layer/kind value below was confirmed by decoding real
      // tiles from the live Protomaps build (mapbox_vector_tile against
      // several real cities/regions), not guessed - vector_layers is
      // earth/water/landcover/landuse/roads/buildings/boundaries/places/pois.
      // Two source-layer names from an earlier pass ("transportation" and
      // singular "building"/"boundary") never actually existed in this
      // schema and silently drew nothing; removed rather than kept as dead
      // weight. landcover exists in the schema but was empty in every real
      // tile sampled (city and rural alike), so it's left minimal here.
      layers: [
        { id: "bg", type: "background", paint: { "background-color": "#f2efe9" } },
        // landuse carries both human land use (residential/commercial/
        // school/pedestrian - 380 pedestrian-kind features alone in one
        // dense Paris tile) and natural terrain (forest/farmland/wetland/
        // bare_rock) in a single layer - grouped into a handful of colors
        // instead of one flat beige so parks, campuses, and plazas actually
        // read differently from each other.
        { id: "landuse", type: "fill", source: "offline-vector", "source-layer": "landuse",
          paint: {
            "fill-color": [
              "match", ["get", "kind"],
              ["park", "garden", "forest", "wood", "nature_reserve", "grass", "grassland",
               "meadow", "recreation_ground", "golf_course", "scrub", "protected_area"], "#c9e6bd",
              ["wetland"], "#bfe0d6",
              ["farmland"], "#ede3c6",
              ["school", "college", "university", "kindergarten", "hospital"], "#dfe6f5",
              ["commercial", "industrial"], "#ece1d3",
              ["residential"], "#eae6de",
              ["pedestrian", "platform"], "#e6e0d3",
              ["bare_rock", "quarry", "landfill"], "#d9d5cb",
              "#e6e2d8",
            ],
          } },
        { id: "landcover", type: "fill", source: "offline-vector", "source-layer": "landcover", paint: { "fill-color": "#d0e3c8", "fill-opacity": 0.6 } },
        { id: "water", type: "fill", source: "offline-vector", "source-layer": "water", paint: { "fill-color": "#a0c8f0" } },
        { id: "earth", type: "fill", source: "offline-vector", "source-layer": "earth", paint: { "fill-color": "#e0e4e8" } },
        // roads.kind (highway/major_road/minor_road/path/other/rail/ferry) is
        // a coarse bucket; kind_detail (motorway/trunk/primary/secondary/
        // tertiary/residential/service/footway/cycleway/...) is what real
        // road-hierarchy styling needs - confirmed the full value set live
        // against several cities rather than guessing at OSM's usual list.
        // Split into a solid layer and a dashed tunnel layer (see
        // ROAD_LINE_COLOR/WIDTH above for why) so a tunnel reads as a road
        // running under whatever's actually on the surface there.
        { id: "roads", type: "line", source: "offline-vector", "source-layer": "roads",
          filter: ["!=", ["get", "is_tunnel"], true],
          layout: { "line-cap": "round", "line-join": "round" },
          paint: { "line-color": ROAD_LINE_COLOR, "line-width": ROAD_LINE_WIDTH } },
        { id: "roads-tunnel", type: "line", source: "offline-vector", "source-layer": "roads",
          filter: ["==", ["get", "is_tunnel"], true],
          layout: { "line-cap": "round", "line-join": "round" },
          paint: { "line-color": ROAD_LINE_COLOR, "line-width": ROAD_LINE_WIDTH, "line-dasharray": [2, 1.5] } },
        // Road names, drivable roads only (not every footway/service drive) -
        // symbol-placement "line" draws the text following the road's own
        // path instead of one fixed point, which is how street labels are
        // normally shown on a map.
        { id: "road-labels", type: "symbol", source: "offline-vector", "source-layer": "roads",
          minzoom: 13,
          filter: ["all",
            ["has", "name"],
            ["in", ["get", "kind_detail"], ["literal", ["motorway", "trunk", "primary", "secondary", "tertiary", "residential", "unclassified", "living_street"]]],
          ],
          layout: {
            "text-field": ["coalesce", ["get", "name:en"], ["get", "name"]],
            "text-font": ["Noto Sans Regular"],
            "text-size": 11,
            "symbol-placement": "line",
            "text-letter-spacing": 0.02,
          },
          paint: { "text-color": "#4a4436", "text-halo-color": "#f7f4ee", "text-halo-width": 1.2 } },
        { id: "water-labels", type: "symbol", source: "offline-vector", "source-layer": "water",
          minzoom: 12,
          filter: ["has", "name"],
          layout: {
            "text-field": ["coalesce", ["get", "name:en"], ["get", "name"]],
            "text-font": ["Noto Sans Regular"],
            "text-size": 11,
          },
          paint: { "text-color": "#5a83ad", "text-halo-color": "#eef5fc", "text-halo-width": 1.2 } },
        { id: "buildings", type: "fill", source: "offline-vector", "source-layer": "buildings",
          paint: { "fill-color": "#d9d6ce", "fill-outline-color": "#c7c2b6" } },
        // "boundaries" carries country/region/county/locality all in one layer -
        // confirmed by decoding a real tile that county-level lines outnumber
        // country-level 7-to-1, which is what was drowning the map in orange.
        // Only country + region (e.g. England/Scotland/Wales) render here now.
        { id: "boundaries", type: "line", source: "offline-vector", "source-layer": "boundaries",
          filter: ["in", ["get", "kind"], ["literal", ["country", "region"]]],
          paint: {
            "line-color": ["match", ["get", "kind"], "country", "#e05d00", "#f2a950"],
            "line-width": ["match", ["get", "kind"], "country", 2.5, 1.2],
          } },
        // Points of interest are a real gap without this - previously nothing
        // from the "pois" source-layer rendered at all. That layer is very
        // dense at street level (2000+ features per tile in a real downtown
        // sample, mostly micro-infrastructure like street lamps and traffic
        // signals), so this is a curated allow-list of the kinds a student
        // browsing a map actually cares about, every one confirmed present
        // in real tiles across several cities rather than assumed from a
        // generic OSM tag list. minzoom 13 keeps it from cluttering anything
        // wider than a neighborhood view.
        { id: "pois", type: "circle", source: "offline-vector", "source-layer": "pois",
          minzoom: 13,
          filter: ["in", ["get", "kind"], ["literal", [
            "restaurant", "cafe", "fast_food", "bakery", "bar", "pub", "nightclub",
            "school", "college", "university", "library",
            "supermarket", "convenience", "clothes", "shoes", "jewelry", "gift",
            "hairdresser", "beauty", "cosmetics", "fabric", "mobile_phone", "dry_cleaning", "optician",
            "station", "bus_stop", "subway_entrance", "aerodrome", "terminal",
            "museum", "theatre", "attraction", "artwork", "memorial", "place_of_worship",
            "park", "garden", "nature_reserve", "golf_course", "recreation_ground", "theme_park", "marina", "manor",
            "hotel", "love_hotel",
            "bank", "post_office", "pharmacy", "administrative", "courthouse", "information", "social_facility",
          ]]],
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["zoom"], 13, 2.5, 17, 6],
            "circle-color": [
              "match", ["get", "kind"],
              ["restaurant", "cafe", "fast_food", "bakery", "bar", "pub", "nightclub"], "#e8734a",
              ["school", "college", "university", "library"], "#4a7fd6",
              ["supermarket", "convenience", "clothes", "shoes", "jewelry", "gift",
               "hairdresser", "beauty", "cosmetics", "fabric", "mobile_phone", "dry_cleaning", "optician"], "#9b59b6",
              ["station", "bus_stop", "subway_entrance", "aerodrome", "terminal"], "#6b7280",
              ["museum", "theatre", "attraction", "artwork", "memorial", "place_of_worship",
               "park", "garden", "nature_reserve", "golf_course", "recreation_ground", "theme_park", "marina", "manor"], "#16a085",
              ["hotel", "love_hotel"], "#8b5e3c",
              "#34495e",
            ],
            "circle-stroke-color": "#ffffff",
            "circle-stroke-width": 1,
          } },
        { id: "poi-labels", type: "symbol", source: "offline-vector", "source-layer": "pois",
          minzoom: 15,
          filter: ["all",
            ["has", "name"],
            ["in", ["get", "kind"], ["literal", [
              "restaurant", "cafe", "fast_food", "bakery", "bar", "pub", "nightclub",
              "school", "college", "university", "library", "supermarket",
              "station", "museum", "theatre", "attraction", "place_of_worship",
              "park", "hotel", "bank", "post_office", "pharmacy",
            ]]],
          ],
          layout: {
            "text-field": ["coalesce", ["get", "name:en"], ["get", "name"]],
            "text-font": ["Noto Sans Regular"],
            "text-size": 10,
            "text-offset": [0, 1.1],
            "text-anchor": "top",
          },
          paint: { "text-color": "#3a3a3a", "text-halo-color": "#ffffff", "text-halo-width": 1.2 } },
        // "places" has a name for the local language plus per-language
        // "name:xx" alternates (confirmed on a real Japan tile: "name:en" is
        // present on ~530 of 532 features) - coalescing to name:en means Japan
        // gets romanized labels instead of needing CJK glyphs, which would be
        // tens of MB just for this one region's town names.
        // population_rank (not sort_rank, which was empty in every extract
        // checked) is what's actually populated, confirmed on real UK data:
        // 12 for Dublin/Glasgow down to 4 for 2000-person villages. Used to
        // drop the smallest hamlets and to prioritize which labels win
        // MapLibre's built-in collision handling at low zoom.
        { id: "place-labels", type: "symbol", source: "offline-vector", "source-layer": "places",
          filter: [">=", ["coalesce", ["get", "population_rank"], 0], 5],
          layout: {
            "text-field": ["coalesce", ["get", "name:en"], ["get", "name"]],
            "text-font": ["Noto Sans Regular"],
            "text-size": ["match", ["get", "kind"], "country", 16, "region", 13, "locality", 11, 10],
            "symbol-sort-key": ["*", -1, ["coalesce", ["get", "population_rank"], 0]],
          },
          paint: {
            "text-color": "#2b2b2b",
            "text-halo-color": "#f7f4ee",
            "text-halo-width": 1.3,
          } },
      ],
    };
  } else {
    styleObj = {
      version: 8,
      sources: { "offline-raster": {
        type: "raster",
        tiles: [`${baseUrl}/tiles/${safeId}/{z}/{x}/{y}.png`],
        tileSize: 256,
        maxzoom: Number.isFinite(maxzoom) ? maxzoom : 15,
      } },
      layers: [{ id: "raster-layer", type: "raster", source: "offline-raster" }],
    };
  }

  currentMap = new maplibregl.Map({ container: "map-container", center: startCenter, zoom: startZoom, style: styleObj });
  currentMap.addControl(new maplibregl.NavigationControl());

  if (Array.isArray(bounds) && bounds.length === 4) {
    // bounds = [minLon, minLat, maxLon, maxLat], exactly what fitBounds expects.
    currentMap.fitBounds(bounds, { padding: 20, duration: 0 });
    // A whole-world map fitted to a phone has no country names yet. They
    // start at zoom 2, so open there.
    if (bounds[2] - bounds[0] > 300) currentMap.jumpTo({ center: [15, 30], zoom: 2 });
  }
}

function closeMap() { $("map-overlay").style.display = "none"; }

document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-open-map]");
  if (!btn) return;
  let bounds = null;
  try { bounds = JSON.parse(btn.dataset.mapBounds || "null"); } catch { bounds = null; }
  const maxzoom = btn.dataset.mapMaxzoom ? Number(btn.dataset.mapMaxzoom) : null;
  openMap(btn.dataset.openMap, btn.dataset.mapName, btn.dataset.mapFormat, bounds, maxzoom);
});
