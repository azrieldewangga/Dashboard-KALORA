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
    var key = nodes.map(function (n) { return n.node_id; }).join("|");
    if (key !== lastNodeKey) {
      lastNodeKey = key;
      var sel = $("filter-node");
      sel.innerHTML = '<option value="">Semua node</option>' + nodes.map(function (n) {
        return '<option value="' + esc(n.node_id) + '">' + esc(n.node_id) + "</option>";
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
  /* KALORA-02 belum punya sensor gerak & GNSS yang siap: tampilkan nilai bawaan.
     RSSI Wi-Fi, tetangga BLE, status, kondisi, buzzer, dan perintah GNSS tetap data asli. */
  var DUMMY = {
    "KALORA-02": { label: "diam", gps: { mode: "simulasi", lat: null, lon: null, sats: 0, hdop: -1 } }
  };
  function withDummy(n) {
    var d = DUMMY[n.node_id];
    if (!d) return n;
    var o = {};
    for (var k in n) o[k] = n[k];
    for (var k2 in d) o[k2] = d[k2];
    return o;
  }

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
    box.innerHTML = shown.map(withDummy).map(function (n) {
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
        '<div class="node-head"><h3>' + esc(n.node_id) + '</h3><span class="chip">' + icon(n.status) + st.label + "</span></div>" +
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

  /* -------- peta digital fencing --------
     Titik 0 (tidak digambar) = lokasi access point Wi-Fi, pusat pagar digital.
     Jarak kalung dari titik 0 dan radius BLE diperkirakan dengan model log-distance:
       d = 10 ^ ((RSSI@1m - RSSI) / (10 * n))   [meter]
     Pagar = jarak untuk ambang Wi-Fi, jadi kalung di luar pagar <=> RSSI Wi-Fi < ambang
     <=> server memberi status keluar_zona dan buzzer level 2 ke kalung tersebut. */
  var WIFI_MODEL = { p1m: -40, n: 2.5 };
  var BLE_MODEL = { p1m: -59, n: 2.0 };
  var thresholds = { ambang_wifi_luar: -70, ambang_ble_jauh: -85 };
  function rssiToM(rssi, m) { return Math.pow(10, (m.p1m - rssi) / (10 * m.n)); }
  function fmtM(d) { return d < 10 ? d.toFixed(1) + " m" : Math.round(d) + " m"; }

  var VW = 640, VH = 400;
  /* Kepala sapi untuk penanda kalung (viewBox 100 x 84, titik tengah kepala ~ (50, 48)). */
  var COW_W = 30, COW_H = COW_W * 84 / 100;
  var COW_DEFS = '<defs>' +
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
    '</symbol></defs>';
  function renderMap() {
    var box = $("map");
    var fenceR = rssiToM(thresholds.ambang_wifi_luar, WIFI_MODEL);
    var bleMax = rssiToM(thresholds.ambang_ble_jauh, BLE_MODEL);
    var onMap = nodes.filter(function (n) { return n.wifi_rssi != null; });   // belum pernah kirim = tidak digambar
    var items = onMap.map(function (n, i) {
      var ang = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(onMap.length, 1) + 0.35;
      var dist = rssiToM(n.wifi_rssi, WIFI_MODEL);
      var best = n.neighbors.length ? n.neighbors.reduce(function (a, b) { return b.rssi > a.rssi ? b : a; }) : null;
      var bleR = best ? rssiToM(best.rssi, BLE_MODEL) : bleMax;
      return { n: n, ang: ang, dist: dist, best: best, bleR: bleR, out: n.wifi_rssi < thresholds.ambang_wifi_luar,
        alarm: n.buzzer > 0 || !!n.search };
    });
    var R = fenceR * 1.25;
    items.forEach(function (it) { R = Math.max(R, (it.dist + Math.min(it.bleR, fenceR)) * 1.08); });
    var s = (Math.min(VW, VH) / 2 - 16) / R;   // px per meter
    var cx = VW / 2, cy = VH / 2;

    var svg = '<svg viewBox="0 0 ' + VW + " " + VH + '" preserveAspectRatio="xMidYMid meet">' + COW_DEFS;
    svg += '<circle class="fence" cx="' + cx + '" cy="' + cy + '" r="' + (fenceR * s).toFixed(1) + '"><title>Pagar digital: ' +
      fmtM(fenceR) + " (ambang Wi-Fi " + thresholds.ambang_wifi_luar + " dBm)</title></circle>";
    svg += '<text class="fence-lbl" x="' + cx + '" y="' + (cy - fenceR * s - 6).toFixed(1) + '">Pagar ' + fmtM(fenceR) + "</text>";
    items.forEach(function (it) {
      var n = it.n, off = n.status === "offline";
      var x = cx + Math.cos(it.ang) * it.dist * s, y = cy + Math.sin(it.ang) * it.dist * s;
      var bleCls = !it.best ? "ble none" : (it.best.rssi < thresholds.ambang_ble_jauh ? "ble far" : "ble");
      var col = (STATUS[n.status] || STATUS.offline).color;
      var tip = n.node_id + "\nRSSI Wi-Fi " + num(n.wifi_rssi) + " dBm ≈ " + fmtM(it.dist) + " dari pusat" +
        (it.out ? " (di luar pagar)" : " (di dalam pagar)") +
        "\nStatus " + (STATUS[n.status] || STATUS.offline).label + ", buzzer " + BUZ[n.buzzer] +
        (n.gnss && n.gnss.on ? ", GNSS nyala" : "") + (n.search ? ", mode cari aktif" : "") +
        "\n" + (it.best ? "Tetangga BLE terkuat " + it.best.id + " " + num(it.best.rssi) + " dBm ≈ " + fmtM(it.bleR) : "Tidak ada tetangga BLE");
      svg += '<g class="collar' + (off ? " off" : "") + (matchNode(n) ? "" : " dim") + (it.alarm && !off ? " alarm" : "") + '"><title>' + esc(tip) + "</title>";
      svg += '<circle class="' + bleCls + '" cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="' + Math.max(it.bleR * s, 4).toFixed(1) + '"/>';
      if (it.alarm && !off) svg += '<circle class="pulse" cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="20"/>';
      // lingkaran warna status di belakang kepala sapi
      svg += '<circle class="dot" cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="20" fill="' + col + '"/>';
      svg += '<use class="cow" href="#cow" x="' + (x - COW_W / 2).toFixed(1) + '" y="' + (y - COW_H * 48 / 84).toFixed(1) +
        '" width="' + COW_W + '" height="' + COW_H.toFixed(1) + '"/>';
      svg += '<text class="lbl" x="' + (x + 25).toFixed(1) + '" y="' + (y + 4).toFixed(1) + '">' + esc(n.node_id) +
        (it.alarm && !off ? " · buzzer!" : "") + "</text></g>";
    });
    svg += "</svg>";
    if (!onMap.length) svg += '<p class="empty map-empty">Menunggu data kalung…</p>';
    box.innerHTML = svg;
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
  function loadConfig() {
    getJSON("/api/config").then(function (c) {
      if (document.activeElement !== $("cfg-wifi")) $("cfg-wifi").value = c.ambang_wifi_luar;
      if (document.activeElement !== $("cfg-ble")) $("cfg-ble").value = c.ambang_ble_jauh;
      thresholds = c; renderMap();
    }).catch(function () {});
  }
  $("cfg-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var msg = $("cfg-msg"), w = parseFloat($("cfg-wifi").value), b = parseFloat($("cfg-ble").value);
    if (isNaN(w) || isNaN(b)) { msg.className = "msg err"; msg.textContent = "Isi kedua ambang dengan angka."; return; }
    fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "kalora" }, body: JSON.stringify({ ambang_wifi_luar: w, ambang_ble_jauh: b }) })
      .then(authCheck).then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); })
      .then(function (c) { thresholds = c; renderMap(); msg.className = "msg ok"; msg.textContent = "Tersimpan. Berlaku di kiriman berikutnya."; })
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
    }).catch(function () { setConn(false); });
  }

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

  renderMap(); loadConfig(); loadTelegram();
  poll(); setInterval(poll, 3000);
})();
