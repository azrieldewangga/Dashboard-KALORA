/* KALORA Dashboard - polling ke /api/latest & /api/events (3 dtk), /api/history (10 dtk). */
(function () {
  "use strict";

  var STATUS = {
    aman: { label: "Aman", icon: '<path d="M5 12.5 10 17.5 19 7"/><circle cx="12" cy="12" r="9.5"/>', color: "#1f8a4f" },
    terpisah_kawanan: { label: "Terpisah kawanan", icon: '<circle cx="6" cy="12" r="3"/><circle cx="18" cy="12" r="3"/><path d="M10.5 12h3" stroke-dasharray="1 2"/>', color: "#d4a512" },
    keluar_zona: { label: "Keluar zona", icon: '<path d="M12 3 2.5 20h19L12 3Z"/><path d="M12 10v4.5M12 17.4v.1"/>', color: "#c9392f" },
    offline: { label: "Offline", icon: '<circle cx="12" cy="12" r="9.5"/><path d="M7.5 12h9"/>', color: "#7a847e" }
  };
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
  function num(v, d) { return v == null ? "-" : Number(v).toFixed(d == null ? 0 : d); }
  function getJSON(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) {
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
  var selected = null;
  var lastBuzzKey = "";

  /* -------- kartu node -------- */
  function renderNodes() {
    var box = $("nodes");
    if (!nodes.length) {
      box.innerHTML = '<p class="empty">Menunggu data pertama dari ESP32 atau simulator…</p>';
      return;
    }
    box.innerHTML = nodes.map(function (n) {
      var st = STATUS[n.status] || STATUS.offline;
      var off = n.status === "offline";
      var nb = n.neighbors.length
        ? '<ul class="nb">' + n.neighbors.map(function (b) {
            return '<li><span>' + esc(b.id) + '</span><span class="muted">' + num(b.rssi) + " dBm · " + num(b.age_s) + " d lalu</span></li>";
          }).join("") + "</ul>"
        : '<p class="muted" style="margin:0">Tidak ada tetangga BLE terdengar.</p>';
      var gps = n.gps;
      var gpsInfo = (gps.mode === "fix" ? " · " + gps.sats + " satelit, HDOP " + (gps.hdop < 0 ? "?" : num(gps.hdop, 1)) : "");
      var reason = off
        ? "Tidak mengirim data lebih dari " + 30 + " detik. Status terakhir: " + (STATUS[n.last_status] || STATUS.offline).label + "."
        : n.reason;
      var ov = "";
      if (n.override) {
        ov = '<p class="ov">Override buzzer: ' + BUZ[n.override.buzzer] + " (" + Math.ceil(n.override.remaining_s) + " d lagi) · " +
          (n.override.applied ? "sudah diterapkan" : "menunggu kiriman ESP32 berikutnya") + "</p>";
      }
      return '<article class="node" data-status="' + esc(n.status) + '">' +
        '<div class="node-head"><h3>' + esc(n.node_id) + '</h3><span class="chip">' + icon(n.status) + st.label + "</span></div>" +
        '<div class="node-body">' +
        '<p class="reason">' + esc(reason) + "</p>" +
        '<dl class="kv">' +
        "<div><dt>Perilaku terakhir</dt><dd>" + esc(BEHAV[n.label] || n.label) + "</dd></div>" +
        "<div><dt>Indeks aktivitas (ODBA)</dt><dd>" + num(n.activity, 2) + " g</dd></div>" +
        "<div><dt>RSSI Wi-Fi</dt><dd>" + num(n.wifi_rssi) + " dBm</dd></div>" +
        "<div><dt>Buzzer saat ini</dt><dd>" + n.buzzer + " · " + BUZ[n.buzzer] + "</dd></div>" +
        '<div><dt>Mode GNSS</dt><dd><span class="badge ' + esc(gps.mode) + '">' + esc(GPS[gps.mode] || gps.mode) + "</span>" + esc(gpsInfo) + "</dd></div>" +
        "<div><dt>Terakhir terlihat</dt><dd>" + esc(ago(n.seconds_ago)) + "</dd></div>" +
        "</dl>" + ov +
        '<div><p class="sub">Tetangga BLE</p>' + nb + "</div>" +
        "</div></article>";
    }).join("");
  }

  /* -------- peta -------- */
  var map = null, markers = {}, centered = false;
  function initMap() {
    if (typeof L === "undefined") { $("map").innerHTML = '<p class="empty" style="padding:16px">Peta tidak dapat dimuat (perlu internet untuk Leaflet dan tile OpenStreetMap).</p>'; return; }
    map = L.map("map").setView([-7.2756, 112.793], 16);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(map);
  }
  function pinIcon(n) {
    var c = (STATUS[n.status] || STATUS.offline).color;
    var sim = n.gps.mode === "simulasi";
    return L.divIcon({
      className: "", iconSize: [22, 22], iconAnchor: [11, 11],
      html: '<div class="pin' + (sim ? " sim" : "") + '" style="background:' + c + '">' + esc(n.node_id.slice(-2)) + "</div>"
    });
  }
  function renderMap() {
    if (!map) return;
    var seen = {};
    nodes.forEach(function (n) {
      var ll = [n.gps.lat, n.gps.lon];
      seen[n.node_id] = true;
      var tip = "<strong>" + esc(n.node_id) + "</strong><br>" + (STATUS[n.status] || STATUS.offline).label +
        "<br>" + esc(GPS[n.gps.mode] || n.gps.mode) + (n.gps.mode === "simulasi" ? " (simulasi)" : "");
      if (markers[n.node_id]) {
        markers[n.node_id].setLatLng(ll).setIcon(pinIcon(n)).setTooltipContent(tip);
      } else {
        markers[n.node_id] = L.marker(ll, { icon: pinIcon(n), title: n.node_id }).bindTooltip(tip).addTo(map);
      }
    });
    Object.keys(markers).forEach(function (k) { if (!seen[k]) { map.removeLayer(markers[k]); delete markers[k]; } });
    if (!centered && nodes.length) { map.setView([nodes[0].gps.lat, nodes[0].gps.lon], 17); centered = true; }
  }

  /* -------- pengaturan buzzer -------- */
  function renderBuzz() {
    var key = nodes.map(function (n) { return n.node_id; }).join("|");
    if (key !== lastBuzzKey) {
      lastBuzzKey = key;
      $("buzz").innerHTML = nodes.length ? nodes.map(function (n) {
        return '<div class="buzz-row" data-node="' + esc(n.node_id) + '"><strong>' + esc(n.node_id) + "</strong>" +
          '<div class="buzz-btns">' + [0, 1, 2].map(function (lv) {
            return '<button type="button" class="btn" data-lv="' + lv + '">' + lv + " · " + BUZ[lv] + "</button>";
          }).join("") + '</div><p class="buzz-state" data-state></p></div>';
      }).join("") : '<p class="empty">Belum ada node.</p>';

      var sel = $("chart-node"), prev = selected;
      sel.innerHTML = nodes.map(function (n) { return '<option value="' + esc(n.node_id) + '">' + esc(n.node_id) + "</option>"; }).join("");
      selected = nodes.some(function (n) { return n.node_id === prev; }) ? prev : (nodes[0] && nodes[0].node_id);
      sel.value = selected || "";
      if (selected !== prev) loadHistory();
    }
    nodes.forEach(function (n) {
      var row = document.querySelector('.buzz-row[data-node="' + CSS.escape(n.node_id) + '"] [data-state]');
      if (!row) return;
      row.textContent = n.override
        ? "Override " + BUZ[n.override.buzzer] + ": " + Math.ceil(n.override.remaining_s) + " d · " + (n.override.applied ? "sudah diterapkan" : "menunggu kiriman ESP32 berikutnya")
        : "";
    });
  }
  $("buzz").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-lv]");
    if (!b) return;
    var node = b.closest(".buzz-row").dataset.node, lv = +b.dataset.lv;
    var st = b.closest(".buzz-row").querySelector("[data-state]");
    st.textContent = "Mengirim perintah…";
    fetch("/api/command", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ node_id: node, buzzer: lv, seconds: 10 }) })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); })
      .then(function () { st.textContent = "Perintah dikirim: " + BUZ[lv] + ". Menunggu kiriman ESP32 berikutnya (maks. ±10 detik)."; poll(); })
      .catch(function (err) { st.textContent = "Gagal: " + err.message; });
  });

  /* -------- config -------- */
  function loadConfig() {
    getJSON("/api/config").then(function (c) {
      if (document.activeElement !== $("cfg-wifi")) $("cfg-wifi").value = c.ambang_wifi_luar;
      if (document.activeElement !== $("cfg-ble")) $("cfg-ble").value = c.ambang_ble_jauh;
      thresholds = c; updateGuides();
    }).catch(function () {});
  }
  $("cfg-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var msg = $("cfg-msg"), w = parseFloat($("cfg-wifi").value), b = parseFloat($("cfg-ble").value);
    if (isNaN(w) || isNaN(b)) { msg.className = "msg err"; msg.textContent = "Isi kedua ambang dengan angka."; return; }
    fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ambang_wifi_luar: w, ambang_ble_jauh: b }) })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); })
      .then(function (c) { thresholds = c; updateGuides(); msg.className = "msg ok"; msg.textContent = "Tersimpan. Berlaku di kiriman berikutnya."; })
      .catch(function (err) { msg.className = "msg err"; msg.textContent = "Gagal menyimpan: " + err.message; });
  });

  /* -------- kejadian -------- */
  function renderEvents(list) {
    var tb = $("events");
    if (!list.length) { tb.innerHTML = '<tr><td colspan="4" class="empty">Belum ada kejadian.</td></tr>'; return; }
    function tag(s) { return s ? '<span class="tag" data-s="' + esc(s) + '">' + esc((STATUS[s] || { label: s }).label) + "</span>" : '<span class="muted">awal</span>'; }
    tb.innerHTML = list.map(function (e) {
      return '<tr><td class="t">' + esc(dt(e.time)) + "</td><td>" + esc(e.node_id) + "</td><td>" + tag(e.old_status) + " → " + tag(e.new_status) + "</td><td>" + esc(e.reason) + "</td></tr>";
    }).join("");
  }

  /* -------- grafik -------- */
  var thresholds = { ambang_wifi_luar: -70, ambang_ble_jauh: -85 };
  var chBeh = null, chRssi = null;
  var guidePlugin = {
    id: "guides",
    afterDatasetsDraw: function (chart) {
      if (chart.canvas.id !== "chart-rssi") return;
      var y = chart.scales.y, a = chart.chartArea, ctx = chart.ctx;
      [[thresholds.ambang_wifi_luar, "#0d5fa8", "Ambang Wi-Fi"], [thresholds.ambang_ble_jauh, "#a04a00", "Ambang BLE"]].forEach(function (g) {
        var py = y.getPixelForValue(g[0]);
        if (py < a.top || py > a.bottom) return;
        ctx.save(); ctx.setLineDash([6, 4]); ctx.strokeStyle = g[1]; ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.moveTo(a.left, py); ctx.lineTo(a.right, py); ctx.stroke();
        ctx.setLineDash([]); ctx.fillStyle = g[1]; ctx.font = "600 11px " + getComputedStyle(document.body).fontFamily;
        ctx.textAlign = "right"; ctx.fillText(g[2] + " " + g[0] + " dBm", a.right - 4, py - 4); ctx.restore();
      });
    }
  };
  function updateGuides() { if (chRssi) { fitRssiAxis(); chRssi.update("none"); } }
  function fitRssiAxis() {
    var vals = [thresholds.ambang_wifi_luar, thresholds.ambang_ble_jauh];
    chRssi.data.datasets.forEach(function (d) { d.data.forEach(function (v) { if (v != null) vals.push(v); }); });
    chRssi.options.scales.y.min = Math.floor((Math.min.apply(null, vals) - 5) / 5) * 5;
    chRssi.options.scales.y.max = Math.ceil((Math.max.apply(null, vals) + 5) / 5) * 5;
  }
  function initCharts() {
    if (typeof Chart === "undefined") {
      document.querySelectorAll(".chart-box").forEach(function (b) { b.innerHTML = '<p class="empty">Chart.js tidak dapat dimuat (perlu internet).</p>'; });
      return;
    }
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    Chart.defaults.color = "#53645a";
    var common = { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: "index", intersect: false }, plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } } };
    chBeh = new Chart($("chart-beh"), {
      type: "bar",
      data: { labels: [], datasets: [
        { label: "Diam", data: [], backgroundColor: "#5b7d9a", stack: "s" },
        { label: "Merumput", data: [], backgroundColor: "#4c9a5f", stack: "s" },
        { label: "Berjalan", data: [], backgroundColor: "#d98a2b", stack: "s" }
      ] },
      options: Object.assign({}, common, { scales: { x: { stacked: true, ticks: { maxTicksLimit: 6, maxRotation: 0 }, grid: { display: false } }, y: { stacked: true, title: { display: true, text: "label per 10 dtk" }, ticks: { precision: 0 } } } })
    });
    chRssi = new Chart($("chart-rssi"), {
      type: "line",
      data: { labels: [], datasets: [
        { label: "RSSI Wi-Fi", data: [], borderColor: "#0d5fa8", backgroundColor: "#0d5fa8", borderWidth: 2, pointRadius: 0, tension: .2 },
        { label: "RSSI BLE tetangga terkuat", data: [], borderColor: "#a04a00", backgroundColor: "#a04a00", borderWidth: 2, pointRadius: 0, tension: .2, spanGaps: false }
      ] },
      options: Object.assign({}, common, { scales: { x: { ticks: { maxTicksLimit: 6, maxRotation: 0 }, grid: { display: false } }, y: { title: { display: true, text: "dBm" } } } }),
      plugins: [guidePlugin]
    });
  }
  function loadHistory() {
    if (!selected || !chBeh) return;
    var node = selected;
    getJSON("/api/history?node_id=" + encodeURIComponent(node) + "&minutes=30").then(function (h) {
      if (node !== selected) return;
      var p = h.points, labels = p.map(function (x) { return tm(x.t); });
      chBeh.data.labels = labels;
      ["diam", "merumput", "berjalan"].forEach(function (k, i) { chBeh.data.datasets[i].data = p.map(function (x) { return x.hist[k] || 0; }); });
      chBeh.update("none");
      chRssi.data.labels = labels;
      chRssi.data.datasets[0].data = p.map(function (x) { return x.wifi_rssi; });
      chRssi.data.datasets[1].data = p.map(function (x) { return x.ble_best; });
      fitRssiAxis(); chRssi.update("none");
    }).catch(function () {});
  }
  $("chart-node").addEventListener("change", function () { selected = this.value; loadHistory(); });

  /* -------- polling -------- */
  function poll() {
    Promise.all([getJSON("/api/latest"), getJSON("/api/events?limit=50")]).then(function (r) {
      setConn(true);
      nodes = r[0].nodes;
      renderNodes(); renderMap(); renderBuzz(); renderEvents(r[1].events);
    }).catch(function () { setConn(false); });
  }

  initMap(); initCharts(); loadConfig();
  poll(); setInterval(poll, 3000);
  setInterval(loadHistory, 10000);
  setTimeout(loadHistory, 1200);
})();
