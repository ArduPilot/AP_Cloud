/* Draws the track of every .flight-map[data-track] on the page, now and whenever a details panel is loaded. */
(function () {
  function init(root) {
    (root || document).querySelectorAll(".flight-map:not([data-ready])").forEach(function (el) {
      el.dataset.ready = "1";
      let track = null;
      try { track = JSON.parse(el.dataset.track || "null"); } catch (e) { /* no track */ }
      if (!track || !window.L) { el.outerHTML = '<p class="muted">' + T("No track recorded for this flight.") + "</p>"; return; }
      try {  // the size the user last dragged the map to
        const size = JSON.parse(localStorage.getItem("apcloud-map-size-v2") || "null");
        if (size && size.w > 0 && size.h > 0) { el.style.width = size.w + "px"; el.style.height = size.h + "px"; }
      } catch (e) { /* storage blocked */ }
      const map = L.map(el, {attributionControl: false, zoomSnap: 0.25}).setView([0, 0], 2);  // quarter steps: the fit leaves little spare room
      L.control.attribution({position: "bottomleft"}).addTo(map);  // the bottom right corner is for the resize handle
      const layers = {
        "Street map": L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {maxZoom: 19, attribution: "&copy; OpenStreetMap"}),
        "Satellite": L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
          {maxZoom: 19, maxNativeZoom: 18, attribution: "Tiles &copy; Esri, Maxar, Earthstar Geographics"}),
        "Terrain": L.tileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", {maxZoom: 17,
          attribution: "&copy; OpenStreetMap, SRTM | &copy; OpenTopoMap (CC-BY-SA)"})
      };
      const names = {"Street map": T("Street map"), "Satellite": T("Satellite"), "Terrain": T("Terrain")};  // shown names; the English ones are what is remembered
      let chosen = "Street map";
      try { chosen = localStorage.getItem("apcloud-map-layer") || chosen; } catch (e) { /* storage blocked */ }
      (layers[chosen] || layers["Street map"]).addTo(map);
      const shown = {};
      Object.keys(layers).forEach(function (k) { shown[names[k]] = layers[k]; });
      L.control.layers(shown, null, {collapsed: true}).addTo(map);
      map.on("baselayerchange", function (e) {
        try { localStorage.setItem("apcloud-map-layer", Object.keys(names).find(function (k) { return names[k] === e.name; }) || e.name); } catch (err) { /* ignore */ }
      });
      const l = L.geoJSON(track, {style: {color: "#d33", weight: 3}}).addTo(map);
      map.fitBounds(l.getBounds(), {padding: [30, 30]});  // as close as it can be with the whole flight showing
      const grip = document.createElement("div");  // drag the bottom right corner to resize the map
      grip.className = "map-grip"; grip.title = T("Drag to resize the map");
      el.appendChild(grip);
      grip.addEventListener("pointerdown", function (e) {
        e.preventDefault(); e.stopPropagation();
        const startX = e.clientX, startY = e.clientY, w = el.clientWidth, h = el.clientHeight;  // the inside size: what style.width sets
        grip.setPointerCapture(e.pointerId);
        function move(ev) {
          el.style.width = Math.max(240, w + ev.clientX - startX) + "px";
          el.style.height = Math.max(200, h + ev.clientY - startY) + "px";
          map.invalidateSize();
        }
        function stop() {
          try { localStorage.setItem("apcloud-map-size-v2", JSON.stringify({w: el.clientWidth, h: el.clientHeight})); } catch (err) { /* ignore */ }  // remembered for the next flight
          grip.removeEventListener("pointermove", move); grip.removeEventListener("pointerup", stop); grip.removeEventListener("pointercancel", stop); }
        grip.addEventListener("pointermove", move); grip.addEventListener("pointerup", stop); grip.addEventListener("pointercancel", stop);
      });
      if (window.ResizeObserver) new ResizeObserver(function () { map.invalidateSize(); }).observe(el);  // redraw when the size changes
    });
  }
  document.addEventListener("panelLoaded", function (e) { init(e.target); });
  window.initFlightMaps = init;
  init(document);
})();
