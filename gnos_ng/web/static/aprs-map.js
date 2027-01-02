// APRS-Karte auf Basis des lokal eingebundenen Leaflet (kein CDN).
// Alle Texte aus empfangenen APRS-Daten werden nur als Textknoten gesetzt.

const PLAY_POPUP_CLASS = "aprs-popup";

export function createAprsMap(container, {
  tileMode = "osm",
  homeLat = null,
  homeLon = null,
  onTileError = null,
} = {}) {
  const L = window.L;
  if (!L) {
    return {
      setStations() {},
      focus() {},
      fit() {},
      invalidate() {},
      destroy() {},
    };
  }

  const map = L.map(container, { zoomControl: true, attributionControl: true });
  const markers = new Map();
  let initialViewSet = false;
  let tileErrorShown = false;
  let destroyed = false;

  if (tileMode === "osm") {
    const layer = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: "&copy; OpenStreetMap contributors",
    });
    layer.on("tileerror", () => {
      if (tileErrorShown) return;
      tileErrorShown = true;
      if (onTileError) onTileError();
    });
    layer.addTo(map);
  }

  const lat = Number(homeLat);
  const lon = Number(homeLon);
  if (homeLat != null && homeLon != null &&
      Number.isFinite(lat) && Number.isFinite(lon) &&
      Math.abs(lat) <= 90 && Math.abs(lon) <= 180) {
    map.setView([lat, lon], 9);
    initialViewSet = true;
  } else {
    map.setView([51.16, 10.45], 5);
  }

  function popupFor(station) {
    const popup = document.createElement("div");
    popup.className = PLAY_POPUP_CLASS;
    const lines = [station.call];
    if (station.lat != null && station.lon != null) {
      lines.push(`${Number(station.lat).toFixed(4)}, ${Number(station.lon).toFixed(4)}`);
    }
    if (station.ambiguity) lines.push(`±${station.ambiguity}`);
    if (station.comment) lines.push(station.comment);
    if (station.msg_text) lines.push(station.msg_text);
    if (station.last_transport) lines.push(station.last_transport);
    if (station.last_rx_ts) {
      lines.push(new Date(station.last_rx_ts * 1000).toLocaleString());
    }
    for (const value of lines) {
      if (!value) continue;
      const line = document.createElement("div");
      line.textContent = String(value);
      popup.appendChild(line);
    }
    return popup;
  }

  function setStations(list) {
    if (destroyed) return;
    const seen = new Set();
    for (const station of list || []) {
      const call = String(station.call || "");
      const sLat = Number(station.lat);
      const sLon = Number(station.lon);
      if (!call || station.lat == null || station.lon == null ||
          !Number.isFinite(sLat) || !Number.isFinite(sLon) ||
          Math.abs(sLat) > 90 || Math.abs(sLon) > 180) {
        continue;
      }
      seen.add(call);
      let marker = markers.get(call);
      if (!marker) {
        marker = L.circleMarker([sLat, sLon], {
          radius: 6,
          weight: 2,
          color: "#1f7ae0",
          fillColor: "#39a0ff",
          fillOpacity: 0.8,
        });
        marker.addTo(map);
        markers.set(call, marker);
      } else {
        marker.setLatLng([sLat, sLon]);
      }
      // Positionsunschaerfe sichtbar machen: gestrichelter, groesserer Ring.
      const approx = Number(station.ambiguity || 0) > 0;
      marker.setRadius(approx ? 9 : 6);
      marker.setStyle({
        dashArray: approx ? "4 4" : null,
        color: approx ? "#d18b00" : "#1f7ae0",
        fillColor: approx ? "#ffb000" : "#39a0ff",
        fillOpacity: approx ? 0.45 : 0.8,
      });
      marker.bindPopup(popupFor(station));
      const tooltip = document.createElement("span");
      tooltip.textContent = call;
      marker.bindTooltip(tooltip);
    }
    for (const [call, marker] of markers) {
      if (seen.has(call)) continue;
      marker.remove();
      markers.delete(call);
    }
    if (!initialViewSet && markers.size) fit();
  }

  function fit() {
    if (destroyed || !markers.size) return;
    const group = L.featureGroup([...markers.values()]);
    map.fitBounds(group.getBounds().pad(0.1), { maxZoom: 13 });
    initialViewSet = true;
  }

  function focus(latValue, lonValue, zoom = 12) {
    const fLat = Number(latValue);
    const fLon = Number(lonValue);
    if (destroyed || latValue == null || lonValue == null ||
        !Number.isFinite(fLat) || !Number.isFinite(fLon)) {
      return;
    }
    map.setView([fLat, fLon], zoom);
  }

  return {
    setStations,
    focus,
    fit,
    invalidate() {
      if (!destroyed) map.invalidateSize();
    },
    destroy() {
      if (destroyed) return;
      destroyed = true;
      map.remove();
      markers.clear();
    },
  };
}
