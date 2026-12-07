/* KALORA Dashboard - polling ke /api/latest & /api/events (3 dtk). */
(function () {
  "use strict";

  var STATUS = {
    aman: { label: "Aman", icon: '<path d="M5 12.5 10 17.5 19 7"/><circle cx="12" cy="12" r="9.5"/>', color: "#1f8a4f" },
    terpisah_kawanan: { label: "Terpisah kawanan", icon: '<circle cx="6" cy="12" r="3"/><circle cx="18" cy="12" r="3"/><path d="M10.5 12h3" stroke-dasharray="1 2"/>', color: "#d4a512" },
    keluar_zona: { label: "Keluar zona", icon: '<path d="M12 3 2.5 20h19L12 3Z"/><path d="M12 10v4.5M12 17.4v.1"/>', color: "#c9392f" },
    offline: { label: "Offline", icon: '<circle cx="12" cy="12" r="9.5"/><path d="M7.5 12h9"/>', color: "#7a847e" }
  };
  var KONDISI = { terpisah_kawanan: "Terpisah kawanan", keluar_zona: "Keluar zona" };
  var BEHAV = { diam: "Diam", merumput: "Merumput", berjalan: "Berjalan", belum_ada: "Belum ada label" };
  var GPS = { fix: "Posisi asli", terakhir: "Posisi terakhir", simulasi: "Posisi simulasi" };
  var BUZ = ["Diam", "Bip pendek", "Bip cepat"];

  var $ = function (id) { return document.getElementById(id); };
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function icon(s) { return '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">' + STATUS[s].icon + "</svg>"; }
  function tm(iso) { return new Date(iso).toLocaleTimeString("id-ID", { hour12: false }); }
  function dt(iso) { return new Date(iso).toLocaleString("id-ID", { hour12: false, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }); }
  function ago(s) {
    if (s < 60) return Math.round(s) + " detik lalu";
    if (s < 3600) return Math.floor(s / 60) + " menit " + Math.round(s % 60) + " detik lalu";
    return Math.floor(s / 3600) + " jam lalu";
  }
  // nama tampilan kalung: "Sapi Belang" bila diberi nama, selain itu ID-nya
  function nm(n) { return n.name || n.node_id; }
  function nmFull(n) { return n.name ? n.name + " (" + n.node_id + ")" : n.node_id; }
  function num(v, d) { return v == null ? "-" : Number(v).toFixed(d == null ? 0 : d); }
  // Sesi login habis -> kembali ke halaman login.
  function authCheck(r) {
    if (r.status === 401) { window.location.href = "/login"; throw new Error("Sesi berakhir"); }
    return r;
  }
  function getJSON(url) {
    return fetch(url, { cache: "no-store" }).then(authCheck).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }

  /* -------- koneksi -------- */
  var failures = 0;
  function setConn(ok) {
    failures = ok ? 0 : failures + 1;
    var bad = failures >= 2;
    $("banner").hidden = !bad;
    var c = $("conn");
    c.dataset.state = ok ? "ok" : (bad ? "err" : "wait");
    $("conn-text").textContent = ok ? "Terhubung ke server" : (bad ? "Server tidak terhubung" : "Menghubungkan…");
  }

  /* -------- state -------- */
  var nodes = [];
  var lastBuzzKey = "";

  /* -------- filter (dropdown node + dropdown kondisi) -------- */
  var filter = { node: "", k: "" };
  var KOND_TEXT = { "": "Semua kondisi", terpisah_kawanan: "Terpisah dari kawanan", keluar_zona: "Keluar zona" };
  function matchNode(n) {
    return (!filter.node || n.node_id === filter.node) &&
      (!filter.k || (n.kondisi || []).indexOf(filter.k) >= 0);
  }
  function kondisiTags(list) {
    return list.length
      ? list.map(function (k) { return '<span class="ktag" data-k="' + esc(k) + '">' + esc(KONDISI[k] || k) + "</span>"; }).join(" ")
      : '<span class="muted">normal</span>';
  }
  var lastNodeKey = "";
  function renderFilterOptions() {
    // dropdown node: isi ulang hanya bila daftar node berubah, pilihan dipertahankan
    var key = nodes.map(function (n) { return n.node_id + "=" + (n.name || ""); }).join("|");
    if (key !== lastNodeKey) {
      lastNodeKey = key;
      var sel = $("filter-node");
      sel.innerHTML = '<option value="">Semua node</option>' + nodes.map(function (n) {
        return '<option value="' + esc(n.node_id) + '">' + esc(nmFull(n)) + "</option>";
      }).join("");
      if (filter.node && !nodes.some(function (n) { return n.node_id === filter.node; })) {
        sel.innerHTML += '<option value="' + esc(filter.node) + '">' + esc(filter.node) + " (tidak aktif)</option>";
      }
      sel.value = filter.node;
    }
    // dropdown kondisi: jumlah kalung yang sedang mengalami tiap kondisi (dalam node terpilih)
    var pool = nodes.filter(function (n) { return !filter.node || n.node_id === filter.node; });
    Array.prototype.forEach.call($("filter-kondisi").options, function (o) {
      var c = pool.filter(function (n) { return !o.value || (n.kondisi || []).indexOf(o.value) >= 0; }).length;
      o.textContent = KOND_TEXT[o.value] + " (" + c + ")";
    });
  }
  function applyFilter() {
    renderFilterOptions(); renderNodes(); renderMap();
    evPage = 0; loadEvents();
  }
  $("filter-node").addEventListener("change", function () { filter.node = this.value; applyFilter(); });
  $("filter-kondisi").addEventListener("change", function () { filter.k = this.value; applyFilter(); });

  /* -------- kartu node -------- */

  function renderNodes() {
    var box = $("nodes");
    if (!nodes.length) {
      box.innerHTML = '<p class="empty">Menunggu data pertama dari ESP32 atau simulator…</p>';
      return;
    }
    var shown = nodes.filter(matchNode);
    if (!shown.length) {
      box.innerHTML = '<p class="empty">Tidak ada kalung yang cocok dengan filter ini.</p>';
      return;
    }
    box.innerHTML = shown.map(function (n) {
      var st = STATUS[n.status] || STATUS.offline;
      var off = n.status === "offline";
      var nb = n.neighbors.length
        ? '<ul class="nb">' + n.neighbors.map(function (b) {
            return '<li><span>' + esc(b.id) + '</span><span class="muted">' + num(b.rssi) + " dBm · " + num(b.age_s) + " d lalu</span></li>";
          }).join("") + "</ul>"
        : '<p class="muted" style="margin:0">Tidak ada tetangga BLE terdengar.</p>';
      var gps = n.gps;
      var gpsInfo = (gps.mode === "fix" ? " · " + gps.sats + " satelit, HDOP " + (gps.hdop < 0 ? "?" : num(gps.hdop, 1)) : "");
      var reason = n.never_seen
        ? "Belum pernah mengirim data. Kartu terisi otomatis setelah kiriman pertama dari ESP32."
        : off
        ? "Tidak mengirim data lebih dari " + 30 + " detik. Status terakhir: " + (STATUS[n.last_status] || STATUS.offline).label + "."
        : n.reason;
      var ov = "";
      var busy = cariBusy[n.node_id];
      var cariState = cariMsg[n.node_id] || (n.search
        ? "Mode cari aktif " + Math.ceil(n.search.remaining_s) + " d lagi · " + (n.search.applied ? "sudah diterapkan" : "menunggu kiriman ESP32 berikutnya")
        : "Menyalakan GNSS dan buzzer bip cepat selama 60 detik.");
      var cari = '<div class="node-actions">' +
        '<button type="button" class="btn' + (n.search ? " primary" : "") + '" data-cari data-node="' + esc(n.node_id) + '"' +
        (n.search ? ' data-on="1"' : "") + (busy ? " disabled" : "") + ">" +
        (busy ? "Mengirim…" : (n.search ? "Hentikan mode cari" : "Cari ternak (60 dtk)")) + "</button>" +
        '<p class="buzz-state" role="status">' + esc(cariState) + "</p></div>";
      if (n.override) {
        ov += '<p class="ov">Override buzzer: ' + BUZ[n.override.buzzer] + " (" + Math.ceil(n.override.remaining_s) + " d lagi) · " +
          (n.override.applied ? "sudah diterapkan" : "menunggu kiriman ESP32 berikutnya") + "</p>";
      }
      return '<article class="node" data-status="' + esc(n.status) + '">' +
        '<div class="node-head"><h3>' + esc(nm(n)) + (n.name ? '<span class="node-id">' + esc(n.node_id) + "</span>" : "") + '</h3><span class="chip">' + icon(n.status) + st.label + "</span></div>" +
        '<div class="node-body">' +
        '<p class="reason">' + esc(reason) + "</p>" +
        '<p class="kond"><span class="sub">Kondisi</span> ' + kondisiTags(n.kondisi || []) + "</p>" +
        '<dl class="kv">' +
        "<div><dt>Perilaku terakhir</dt><dd>" + esc(BEHAV[n.label] || n.label) + "</dd></div>" +
        "<div><dt>RSSI Wi-Fi</dt><dd>" + (n.wifi_rssi == null ? "-" : num(n.wifi_rssi) + " dBm") + "</dd></div>" +
        "<div><dt>Buzzer saat ini</dt><dd>" + n.buzzer + " · " + BUZ[n.buzzer] + "</dd></div>" +
        '<div><dt>Mode GNSS</dt><dd>' + (gps.mode
          ? '<span class="badge ' + esc(gps.mode) + '">' + esc(GPS[gps.mode] || gps.mode) + "</span>" + esc(gpsInfo)
          : "-") + "</dd></div>" +
        "<div><dt>Perintah GNSS</dt><dd>" + (n.gnss && n.gnss.on
          ? '<span class="badge gnss-on">Nyala</span> ' + esc(n.gnss.reason)
          : '<span class="badge gnss-off">Mati</span>') + "</dd></div>" +
        "<div><dt>Terakhir terlihat</dt><dd>" + (n.seconds_ago == null ? "Belum pernah" : esc(ago(n.seconds_ago))) + "</dd></div>" +
        "</dl>" + ov +
        '<div><p class="sub">Tetangga BLE</p>' + nb + "</div>" + cari +
        "</div></article>";
    }).join("");
  }

  /* -------- peta digital fencing (Leaflet) --------
     Titik pusat = lokasi access point Wi-Fi (diatur di Pengaturan, dari Google Maps).
     Jarak kalung dari AP dan radius BLE diperkirakan dengan model log-distance:
       d = 10 ^ ((RSSI@1m - RSSI) / (10 * n))   [meter]
     Pagar = jarak untuk ambang Wi-Fi, jadi kalung di luar pagar <=> RSSI Wi-Fi < ambang
     <=> server memberi status keluar_zona dan buzzer level 2 ke kalung tersebut.
     Kalung dengan GPS fix/terakhir digambar di posisi GPS; sisanya di posisi perkiraan RSSI
     (arah tetap, karena RSSI tidak memberi arah). Koordinat hanya untuk tampilan. */
  var WIFI_MODEL = { p1m: -40, n: 2.5 };
  var BLE_MODEL = { p1m: -59, n: 2.0 };
  var thresholds = { ambang_wifi_luar: -70, ambang_ble_jauh: -85, ap_lat: -7.27585, ap_lon: 112.79378 };
  function rssiToM(rssi, m) { return Math.pow(10, (m.p1m - rssi) / (10 * m.n)); }
  function fmtM(d) { return d < 10 ? d.toFixed(1) + " m" : Math.round(d) + " m"; }
  function fmtCoord(lat, lon) { return (+lat).toFixed(6) + ", " + (+lon).toFixed(6); }

  var M_PER_DEG = 111320;
  // geser (lat, lon) sejauh dx meter ke timur dan dy meter ke selatan
  function shift(lat, lon, dx, dy) {
    return [lat - dy / M_PER_DEG, lon + dx / (M_PER_DEG * Math.cos(lat * Math.PI / 180))];
  }
  function gpsPos(g) {
    if (!g || (g.mode !== "fix" && g.mode !== "terakhir")) return null;
    if (g.lat == null || g.lon == null || (g.lat === 0 && g.lon === 0)) return null;
    return [g.lat, g.lon];
  }

  /* Kepala sapi untuk penanda kalung (viewBox 100 x 84), disisipkan sekali lalu dipakai lewat <use>. */
  (function () {
    var d = document.createElement("div");
    d.innerHTML = '<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>' +
      '<clipPath id="cow-clip"><path d="M28 22Q50 14 72 22Q82 26 80 46V66Q80 80 66 80H34Q20 80 20 66V46Q18 26 28 22Z"/></clipPath>' +
      '<symbol id="cow" viewBox="0 0 100 84">' +
        '<g stroke="#2b2325" stroke-width="4" stroke-linejoin="round">' +
          '<ellipse cx="34" cy="15" rx="6" ry="9" transform="rotate(-18 34 15)" fill="#6b6264"/>' +
          '<ellipse cx="66" cy="15" rx="6" ry="9" transform="rotate(18 66 15)" fill="#6b6264"/>' +
          '<ellipse cx="15" cy="40" rx="14" ry="8.5" transform="rotate(-22 15 40)" fill="#5d5557"/>' +
          '<ellipse cx="85" cy="40" rx="14" ry="8.5" transform="rotate(22 85 40)" fill="#5d5557"/>' +
        '</g>' +
        '<g clip-path="url(#cow-clip)">' +
          '<rect x="18" y="14" width="64" height="68" fill="#fff"/>' +
          '<path d="M18 30Q36 14 52 22Q58 38 42 46Q30 52 18 48Z" fill="#6b6264"/>' +
          '<ellipse cx="68" cy="30" rx="9" ry="7" fill="#6b6264"/>' +
          '<ellipse cx="82" cy="54" rx="5" ry="7" fill="#6b6264"/>' +
          '<path d="M18 61Q50 54 82 61V84H18Z" fill="#f7c6d1"/>' +
        '</g>' +
        '<path d="M28 22Q50 14 72 22Q82 26 80 46V66Q80 80 66 80H34Q20 80 20 66V46Q18 26 28 22Z" fill="none" stroke="#2b2325" stroke-width="4.5" stroke-linejoin="round"/>' +
        '<circle cx="39" cy="54" r="4.6" fill="#2b2325"/><circle cx="61" cy="54" r="4.6" fill="#2b2325"/>' +
        '<ellipse cx="45.5" cy="69" rx="1.8" ry="1.4" fill="#d58698"/><ellipse cx="54.5" cy="69" rx="1.8" ry="1.4" fill="#d58698"/>' +
      '</symbol></defs></svg>';
    document.body.appendChild(d.firstChild);
  })();
  var AP_HTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="11" class="ap-bg"/>' +
    '<path d="M6.5 10.2a7.8 7.8 0 0 1 11 0M8.8 12.6a4.5 4.5 0 0 1 6.4 0" class="ap-wave"/><circle cx="12" cy="15.6" r="1.6" class="ap-dot"/></svg>';

  var map = null, fence = null, fenceLbl = null, apMarker = null, layers = {}, lastView = "", emptyEl = null;
  function initMap() {
    if (map) return true;
    if (typeof L === "undefined") { $("map").innerHTML = '<p class="empty map-empty">Peta tidak dapat dimuat.</p>'; return false; }
    var ap = [thresholds.ap_lat, thresholds.ap_lon];
    map = L.map("map", { zoomSnap: 0.5 }).setView(ap, 18);
    var osm = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, referrerPolicy: "strict-origin-when-cross-origin",
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>'
    });
    var sat = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
      maxZoom: 19, attribution: "Citra &copy; Esri, Maxar, Earthstar Geographics"
    });
    osm.addTo(map);
    L.control.layers({ "Jalan": osm, "Satelit": sat }, null, { position: "topright" }).addTo(map);
    L.control.scale({ imperial: false, position: "bottomleft" }).addTo(map);
    fence = L.circle(ap, { radius: 1, className: "fence" }).bindTooltip("", { sticky: true }).addTo(map);
    fenceLbl = L.marker(ap, { interactive: false, keyboard: false,
      icon: L.divIcon({ className: "fence-lbl", html: "", iconSize: null }) }).addTo(map);
    apMarker = L.marker(ap, { keyboard: false, zIndexOffset: -500,
      icon: L.divIcon({ className: "ap-ico", html: AP_HTML, iconSize: [26, 26], iconAnchor: [13, 13] }) }).addTo(map);
    apMarker.bindTooltip("", { direction: "top", offset: [0, -12] });
    emptyEl = document.createElement("p");
    emptyEl.className = "empty map-empty";
    emptyEl.textContent = "Menunggu data kalung…";
    $("map").appendChild(emptyEl);
    return true;
  }

  function renderMap() {
    if (!initMap()) return;
    var ap = [thresholds.ap_lat, thresholds.ap_lon];
    var fenceR = rssiToM(thresholds.ambang_wifi_luar, WIFI_MODEL);
    var bleMax = rssiToM(thresholds.ambang_ble_jauh, BLE_MODEL);

    fence.setLatLng(ap).setRadius(fenceR);
    fence.setTooltipContent("Pagar digital ≈ " + esc(fmtM(fenceR)) + " dari AP (ambang Wi-Fi " + esc(thresholds.ambang_wifi_luar) + " dBm)");
    fenceLbl.setLatLng(shift(ap[0], ap[1], 0, -fenceR));
    fenceLbl.getElement().innerHTML = "<span>Pagar " + esc(fmtM(fenceR)) + "</span>";
    apMarker.setLatLng(ap).setTooltipContent("Access point Wi-Fi<br>" + esc(fmtCoord(ap[0], ap[1])));

    var onMap = nodes.filter(function (n) { return n.wifi_rssi != null; });   // belum pernah kirim = tidak digambar
    var seen = {};
    onMap.forEach(function (n, i) {
      var off = n.status === "offline";
      var ang = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(onMap.length, 1) + 0.35;
      var dist = rssiToM(n.wifi_rssi, WIFI_MODEL);
      var best = n.neighbors.length ? n.neighbors.reduce(function (a, b) { return b.rssi > a.rssi ? b : a; }) : null;
      var bleR = best ? rssiToM(best.rssi, BLE_MODEL) : bleMax;
      var out = n.wifi_rssi < thresholds.ambang_wifi_luar;
      var alarm = (n.buzzer > 0 || !!n.search) && !off;
      var g = gpsPos(n.gps);
      var pos = g || shift(ap[0], ap[1], Math.cos(ang) * dist, Math.sin(ang) * dist);
      var src = g ? (n.gps.mode === "fix" ? "gps" : "last") : "est";
      var st = STATUS[n.status] || STATUS.offline;

      var cls = "collar-ico " + src + (off ? " off" : "") + (matchNode(n) ? "" : " dim") + (alarm ? " alarm" : "");
      var html = (alarm ? '<span class="pulse"></span>' : "") +
        '<span class="dot" style="background:' + st.color + '"></span>' +
        '<svg class="cow" viewBox="0 0 100 84" aria-hidden="true"><use href="#cow"/></svg>' +
        '<span class="lbl">' + esc(nm(n)) + (alarm ? " · buzzer!" : "") + "</span>";
      var bleCls = (!best ? "ble none" : (best.rssi < thresholds.ambang_ble_jauh ? "ble far" : "ble")) +
        (off ? " off" : "") + (matchNode(n) ? "" : " dim");
      var tip = nmFull(n) +
        "\nPosisi: " + (src === "gps" ? "GPS fix (" + fmtCoord(pos[0], pos[1]) + ")"
          : src === "last" ? "GPS terakhir (" + fmtCoord(pos[0], pos[1]) + ")"
          : "perkiraan RSSI, arah tidak diketahui") +
        "\nRSSI Wi-Fi " + num(n.wifi_rssi) + " dBm ≈ " + fmtM(dist) + " dari AP" +
        (out ? " (di luar pagar)" : " (di dalam pagar)") +
        "\nStatus " + st.label + ", buzzer " + BUZ[n.buzzer] +
        (n.gnss && n.gnss.on ? ", GNSS nyala" : "") + (n.search ? ", mode cari aktif" : "") +
        "\n" + (best ? "Tetangga BLE terkuat " + best.id + " " + num(best.rssi) + " dBm ≈ " + fmtM(bleR) : "Tidak ada tetangga BLE");
      var tipHtml = esc(tip).replace(/\n/g, "<br>");

      var ly = layers[n.node_id];
      if (!ly || ly.html !== html || ly.cls !== cls) {
        var ico = L.divIcon({ className: cls, html: html, iconSize: [40, 40], iconAnchor: [20, 20] });
        if (!ly) {
          ly = layers[n.node_id] = {
            marker: L.marker(pos, { icon: ico, keyboard: false }).bindTooltip("", { direction: "top", offset: [0, -16] }).addTo(map)
          };
        } else {
          ly.marker.setIcon(ico);
        }
        ly.html = html; ly.cls = cls;
      }
      seen[n.node_id] = true;
      ly.marker.setLatLng(pos).setZIndexOffset(alarm ? 1000 : 0).setTooltipContent(tipHtml);
      if (ly.bleCls !== bleCls) {
        if (ly.ble) ly.ble.remove();
        ly.bleCls = bleCls;
        ly.ble = L.circle(pos, { radius: 1, className: bleCls, interactive: false }).addTo(map);
      }
      ly.ble.setLatLng(pos).setRadius(Math.max(bleR, 0.5));
    });
    Object.keys(layers).forEach(function (id) {
      if (seen[id]) return;
      layers[id].marker.remove();
      if (layers[id].ble) layers[id].ble.remove();
      delete layers[id];
    });
    emptyEl.hidden = onMap.length > 0;

    // pusatkan ulang hanya bila AP atau pagar berubah, supaya zoom/geser pengguna tidak direset tiap poll
    var view = ap.join(",") + "|" + fenceR.toFixed(2);
    if (view !== lastView) {
      lastView = view;
      locateAp(false);
    }
  }
  // tampilkan AP dan seluruh lingkaran pagar
  function locateAp(animate) {
    if (!map) return;
    var fenceR = rssiToM(thresholds.ambang_wifi_luar, WIFI_MODEL);
    map.fitBounds(L.latLng(thresholds.ap_lat, thresholds.ap_lon).toBounds(fenceR * 2 * 1.6), { maxZoom: 19, animate: animate });
    if (animate && apMarker) apMarker.openTooltip();
  }
  $("locate-ap").addEventListener("click", function () { locateAp(true); });

  /* -------- pengaturan buzzer -------- */
  function renderBuzz() {
    var key = nodes.map(function (n) { return n.node_id + "=" + (n.name || ""); }).join("|");
    if (key !== lastBuzzKey) {
      lastBuzzKey = key;
      $("buzz").innerHTML = nodes.length ? nodes.map(function (n) {
        return '<div class="buzz-row" data-node="' + esc(n.node_id) + '"><strong title="' + esc(nmFull(n)) + '">' + esc(nm(n)) + "</strong>" +
          '<div class="buzz-btns">' + [0, 1, 2].map(function (lv) {
            return '<button type="button" class="btn" data-lv="' + lv + '">' + lv + " · " + BUZ[lv] + "</button>";
          }).join("") + '</div><p class="buzz-state" data-state></p></div>';
      }).join("") : '<p class="empty">Belum ada node.</p>';
    }
    nodes.forEach(function (n) {
      var row = document.querySelector('.buzz-row[data-node="' + CSS.escape(n.node_id) + '"] [data-state]');
      if (!row) return;
      row.textContent = n.override
        ? "Override " + BUZ[n.override.buzzer] + ": " + Math.ceil(n.override.remaining_s) + " d · " + (n.override.applied ? "sudah diterapkan" : "menunggu kiriman ESP32 berikutnya")
        : "";
    });
  }
  /* -------- cari ternak (G4), tombol di kartu node -------- */
  var cariBusy = {}, cariMsg = {};
  $("nodes").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-cari]");
    if (!b) return;
    var node = b.dataset.node, stop = b.dataset.on === "1";
    cariBusy[node] = true; delete cariMsg[node]; renderNodes();
    fetch("/api/search", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "kalora" }, body: JSON.stringify({ node_id: node, seconds: stop ? 0 : 60 }) })
      .then(authCheck).then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); })
      .then(function (j) {
        delete cariBusy[node];
        // tampilkan hasil notifikasi Telegram di kartu selama 20 detik
        if (j.telegram && !stop) {
          cariMsg[node] = j.telegram.ok ? "Mode cari aktif. Notifikasi Telegram terkirim."
            : "Mode cari aktif, tetapi notifikasi Telegram gagal: " + j.telegram.error;
          setTimeout(function () { delete cariMsg[node]; renderNodes(); }, 20000);
        }
        poll();
      })
      .catch(function (err) { delete cariBusy[node]; cariMsg[node] = "Gagal: " + err.message; renderNodes(); });
  });
  $("buzz").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-lv]");
    if (!b) return;
    var node = b.closest(".buzz-row").dataset.node, lv = +b.dataset.lv;
    var st = b.closest(".buzz-row").querySelector("[data-state]");
    st.textContent = "Mengirim perintah…";
    fetch("/api/command", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "kalora" }, body: JSON.stringify({ node_id: node, buzzer: lv, seconds: 10 }) })
      .then(authCheck).then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); })
      .then(function () { st.textContent = "Perintah dikirim: " + BUZ[lv] + ". Menunggu kiriman ESP32 berikutnya (maks. ±10 detik)."; poll(); })
      .catch(function (err) { st.textContent = "Gagal: " + err.message; });
  });

  /* -------- config -------- */
  // "-7.27585, 112.79378" (salinan Google Maps); koma/spasi/titik koma sebagai pemisah
  function parseCoord(s) {
    var m = String(s).trim().match(/^\(?\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*\)?$/);
    if (!m) return null;
    var lat = parseFloat(m[1]), lon = parseFloat(m[2]);
    return lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180 ? [lat, lon] : null;
  }
  function loadConfig() {
    getJSON("/api/config").then(function (c) {
      if (document.activeElement !== $("cfg-wifi")) $("cfg-wifi").value = c.ambang_wifi_luar;
      if (document.activeElement !== $("cfg-ble")) $("cfg-ble").value = c.ambang_ble_jauh;
      if (document.activeElement !== $("cfg-ap")) $("cfg-ap").value = fmtCoord(c.ap_lat, c.ap_lon);
      thresholds = c; renderMap();
    }).catch(function () {});
  }
  $("cfg-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var msg = $("cfg-msg"), w = parseFloat($("cfg-wifi").value), b = parseFloat($("cfg-ble").value);
    if (isNaN(w) || isNaN(b)) { msg.className = "msg err"; msg.textContent = "Isi kedua ambang dengan angka."; return; }
    var ap = parseCoord($("cfg-ap").value);
    if (!ap) { msg.className = "msg err"; msg.textContent = "Koordinat AP tidak valid. Tempel dari Google Maps, contoh: -7.27585, 112.79378"; return; }
    fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "kalora" },
      body: JSON.stringify({ ambang_wifi_luar: w, ambang_ble_jauh: b, ap_lat: ap[0], ap_lon: ap[1] }) })
      .then(authCheck).then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); })
      .then(function (c) {
        thresholds = c; renderMap();
        $("cfg-ap").value = fmtCoord(c.ap_lat, c.ap_lon);
        msg.className = "msg ok"; msg.textContent = "Tersimpan. Ambang berlaku di kiriman berikutnya; peta dipusatkan ke AP.";
      })
      .catch(function (err) { msg.className = "msg err"; msg.textContent = "Gagal menyimpan: " + err.message; });
  });

  /* -------- kejadian (pagination 10 per halaman) -------- */
  var EV_PAGE = 10, evPage = 0, evTotal = 0;
  function renderEvents(res) {
    var tb = $("events"), list = res.events;
    evTotal = res.total;
    var pages = Math.max(1, Math.ceil(evTotal / EV_PAGE));
    if (evPage >= pages) { evPage = pages - 1; loadEvents(); return; }
    $("ev-info").textContent = "Halaman " + (evPage + 1) + " dari " + pages + " · " + evTotal + " kejadian";
    $("ev-prev").disabled = evPage === 0;
    $("ev-next").disabled = evPage >= pages - 1;
    if (!list.length) {
      tb.innerHTML = '<tr><td colspan="5" class="empty">' + (filter.k || filter.node ? "Tidak ada kejadian yang cocok dengan filter ini." : "Belum ada kejadian.") + "</td></tr>";
      return;
    }
    function tag(s) { return s ? '<span class="tag" data-s="' + esc(s) + '">' + esc((STATUS[s] || { label: s }).label) + "</span>" : '<span class="muted">awal</span>'; }
    tb.innerHTML = list.map(function (e) {
      return '<tr><td class="t">' + esc(dt(e.time)) + "</td><td>" + esc(e.node_id) + "</td><td>" + (e.old_status === e.new_status ? tag(e.new_status) : tag(e.old_status) + " → " + tag(e.new_status)) +
        "</td><td>" + kondisiTags(e.kondisi || []) + "</td><td>" + esc(e.reason) + "</td></tr>";
    }).join("");
  }
  function eventsUrl() {
    return "/api/events?limit=" + EV_PAGE + "&offset=" + evPage * EV_PAGE +
      (filter.k ? "&kondisi=" + encodeURIComponent(filter.k) : "") + (filter.node ? "&node_id=" + encodeURIComponent(filter.node) : "");
  }
  function loadEvents() { getJSON(eventsUrl()).then(renderEvents).catch(function () {}); }
  $("ev-prev").addEventListener("click", function () { if (evPage > 0) { evPage--; loadEvents(); } });
  $("ev-next").addEventListener("click", function () { if ((evPage + 1) * EV_PAGE < evTotal) { evPage++; loadEvents(); } });

  /* -------- polling -------- */
  function poll() {
    Promise.all([getJSON("/api/latest"), getJSON(eventsUrl())]).then(function (r) {
      setConn(true);
      nodes = r[0].nodes;
      renderFilterOptions(); renderNodes(); renderMap(); renderBuzz(); renderEvents(r[1]);
      var nk = nodes.map(function (n) { return n.node_id; }).join("|");
      if (nk !== lastNamesKey) loadNames();   // ada kalung baru terdaftar -> perbarui daftar nama
    }).catch(function () { setConn(false); });
  }

  /* -------- nama kalung -------- */
  var lastNamesKey = "", nameMax = 40;
  function loadNames() {
    getJSON("/api/nodes").then(function (res) {
      var box = $("names");
      // jangan ganggu pengguna yang sedang mengetik
      if (box.contains(document.activeElement)) return;
      lastNamesKey = nodes.map(function (n) { return n.node_id; }).join("|");
      nameMax = res.name_max || 40;
      if (!res.nodes.length) { box.innerHTML = '<p class="empty">Belum ada kalung.</p>'; return; }
      box.innerHTML = res.nodes.map(function (n) {
        var id = "nm-" + n.node_id;
        return '<form class="name-row" data-node="' + esc(n.node_id) + '" novalidate>' +
          '<label for="' + esc(id) + '"><span>' + esc(n.node_id) +
          (n.mac && !n.name ? '<span class="badge-new">baru</span>' : "") + "</span>" +
          (n.mac ? "<small>MAC " + esc(n.mac) + "</small>" : "") + "</label>" +
          '<input type="text" id="' + esc(id) + '" maxlength="' + nameMax + '" autocomplete="off" placeholder="Contoh: Sapi Belang" value="' + esc(n.name || "") + '">' +
          '<button type="submit" class="btn">Simpan</button>' +
          '<p class="msg" role="status"></p></form>';
      }).join("");
    }).catch(function () {});
  }
  $("names").addEventListener("submit", function (e) {
    e.preventDefault();
    var f = e.target, node = f.dataset.node, inp = f.querySelector("input"), msg = f.querySelector(".msg"), btn = f.querySelector("button");
    var name = inp.value.replace(/\s+/g, " ").trim();
    if (name.length > nameMax) { msg.className = "msg err"; msg.textContent = "Maksimal " + nameMax + " karakter."; return; }
    btn.disabled = true; msg.className = "msg"; msg.textContent = "Menyimpan…";
    fetch("/api/nodes/name", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "kalora" },
      body: JSON.stringify({ node_id: node, name: name }) })
      .then(authCheck).then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); })
      .then(function (j) {
        inp.value = j.name || "";
        msg.className = "msg ok"; msg.textContent = j.name ? "Tersimpan." : "Nama dihapus.";
        var badge = f.querySelector(".badge-new");
        if (badge && j.name) badge.remove();
        inp.blur(); poll();
      })
      .catch(function (err) { msg.className = "msg err"; msg.textContent = "Gagal: " + err.message; })
      .then(function () { btn.disabled = false; });
  });

  /* -------- notifikasi Telegram -------- */
  function loadTelegram() {
    getJSON("/api/telegram").then(function (t) {
      $("tg-state").textContent = t.ready
        ? "Aktif. Pesan dikirim saat kalung keluar zona, terpisah dari kawanan, atau mode cari diaktifkan."
        : "Belum diatur. Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID di server, lalu jalankan ulang server.";
      $("tg-test").disabled = !t.ready;
    }).catch(function () { $("tg-state").textContent = "Status Telegram tidak dapat dibaca."; });
  }
  $("tg-test").addEventListener("click", function () {
    var b = this, msg = $("tg-msg");
    b.disabled = true; msg.className = "msg"; msg.textContent = "Mengirim…";
    fetch("/api/telegram/test", { method: "POST", headers: { "X-Requested-With": "kalora" } })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); })
      .then(function () { msg.className = "msg ok"; msg.textContent = "Terkirim. Cek chat Telegram-mu."; })
      .catch(function (err) { msg.className = "msg err"; msg.textContent = err.message; })
      .then(function () { b.disabled = false; });
  });

  renderMap(); loadConfig(); loadTelegram(); loadNames();
  poll(); setInterval(poll, 3000);
})();
