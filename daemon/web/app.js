(() => {
  const state = {
    device: null,
    peers: [],
    files: [],
    media: { players: [], system_volume: 50, muted: false },
    audio: { devices: [], bluetooth_available: true },
    peerAudio: [],
    remoteDevices: [],
    exclusiveMode: true,
    browserState: null,
    ai: { configured: false, model: "gemini-3.5-flash-lite", messages: [] },
    aiBusy: false,
    aiTtsEnabled: localStorage.getItem("ecosync_ai_tts") !== "0",
    aiLastSpokenId: "",
    aiSpeaking: false,
    clipboardHistory: [],
    selectedPlayerKey: "",
    activeView: "all",
    ws: null,
    seekingPlayer: null,
    pressingMedia: false,
    mediaIgnoreUntil: 0,
    draggingVolume: false,
    volumeIgnoreUntil: 0,
    token: new URLSearchParams(window.location.search).get("token") || "",
  };

  const $ = (id) => document.getElementById(id);

  const ICONS = {
    play: `<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>`,
    pause: `<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>`,
    prev: `<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="19 20 9 12 19 4 19 20"/><rect x="5" y="4" width="2.5" height="16" rx="1"/></svg>`,
    next: `<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="5 4 15 12 5 20 5 4"/><rect x="16.5" y="4" width="2.5" height="16" rx="1"/></svg>`,
    music: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>`,
    copy: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="4" width="11" height="14" rx="2"/><path d="M5 8v10a2 2 0 0 0 2 2h8"/></svg>`,
    speak: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>`,
  };

  function authHeaders(extra = {}) {
    const headers = { ...extra };
    if (state.token) headers["X-EcoSync-Token"] = state.token;
    return headers;
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 2500);
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} Б`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} КБ`;
    if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`;
    return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} ГБ`;
  }

  function formatTime(ms) {
    const totalSec = Math.max(0, Math.floor((ms || 0) / 1000));
    const h = Math.floor(totalSec / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    const mm = String(m).padStart(h > 0 ? 2 : 1, "0");
    const ss = String(s).padStart(2, "0");
    return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
  }

  function formatTimestamp(tsSec) {
    if (!tsSec) return "";
    const d = new Date(Number(tsSec) * 1000);
    const now = new Date();
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const ss = String(d.getSeconds()).padStart(2, "0");
    const sameDay =
      d.getDate() === now.getDate() &&
      d.getMonth() === now.getMonth() &&
      d.getFullYear() === now.getFullYear();
    if (sameDay) return `${hh}:${mm}:${ss}`;
    const dd = String(d.getDate()).padStart(2, "0");
    const mo = String(d.getMonth() + 1).padStart(2, "0");
    return `${dd}.${mo} ${hh}:${mm}:${ss}`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  /* Clean 360° Circular Battery Ring: Mint-Cyan gradient when connected, Aurora Orange gradient when offline */
  function buildBatteryCircle(battery, connected, idx) {
    const hasBat = battery !== null && battery !== undefined;
    const pct = hasBat ? Math.max(0, Math.min(100, Number(battery))) : 100;
    const r = 31;
    const circ = 2 * Math.PI * r;
    const dash = connected ? ((pct / 100) * circ).toFixed(1) : circ.toFixed(1);
    const gradId = `btCircleGrad_${idx}`;
    const c1 = connected ? "#6ee7b7" : "#facc15";
    const c2 = connected ? "#38bdf8" : "#fb923c";
    const c3 = connected ? "#3b82f6" : "#f472b6";
    const trackColor = connected ? "rgba(56, 189, 248, 0.16)" : "rgba(251, 146, 60, 0.16)";
    const label = connected ? (hasBat ? `${pct}%` : "ON") : "OFF";
    const textColor = connected ? "#f8fafc" : "#fdba74";

    return `
      <svg class="dial-svg" viewBox="0 0 78 78" aria-hidden="true">
        <defs>
          <linearGradient id="${gradId}" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="${c1}" />
            <stop offset="52%" stop-color="${c2}" />
            <stop offset="100%" stop-color="${c3}" />
          </linearGradient>
        </defs>
        <circle cx="39" cy="39" r="${r}" fill="none" stroke="${trackColor}" stroke-width="6.5" />
        <circle
          cx="39" cy="39" r="${r}"
          fill="none"
          stroke="url(#${gradId})"
          stroke-width="6.5"
          stroke-linecap="round"
          stroke-dasharray="${dash} ${circ.toFixed(1)}"
          transform="rotate(-90 39 39)"
        />
        <text x="39" y="44" text-anchor="middle" fill="${textColor}" font-size="15" font-weight="800">${label}</text>
      </svg>
    `;
  }

  function applyViewFilter(view) {
    state.activeView = view;
    document.querySelectorAll(".rail-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === view);
    });
    document.querySelectorAll("[data-section]").forEach((sec) => {
      if (view === "all") {
        sec.classList.remove("hidden");
      } else {
        const tags = (sec.dataset.section || "").split(/\s+/);
        sec.classList.toggle("hidden", !tags.includes(view));
      }
    });
  }

  function renderDeviceInfo() {
    if (!state.device) return;
    $("device-title").textContent = `EcoSync · ${state.device.name}`;
    const mainIp = (state.device.ips || [])[0] || "127.0.0.1";
    $("device-subtitle").textContent = `Linux Mint Hub · http://${mainIp}:${state.device.http_port}`;
    $("local-urls").textContent = (state.device.ips || [])
      .map((ip) => `http://${ip}:${state.device.http_port}`)
      .join("  ·  ");
  }

  function renderHandoffCard() {
    const pill = $("handoff-status-pill");
    const desc = $("handoff-desc");
    const btn = $("handoff-phone-btn");
    const syncBar = $("browser-sync-bar");

    const phone = (state.remoteDevices || [])[0] || null;
    const bs = state.browserState;

    if (phone) {
      pill.textContent = `${phone.name || "Android"} · Онлайн`;
      pill.className = "handoff-status-pill online";
      btn.disabled = false;
    } else {
      pill.textContent = "Телефон офлайн";
      pill.className = "handoff-status-pill";
      btn.disabled = true;
    }

    if (bs && bs.handoff_url) {
      const t = bs.position_sec ? ` · ${formatTime(bs.position_sec * 1000)}` : "";
      syncBar.textContent = `Синхронизация: ${bs.source}${t} — ${bs.title}`;
      desc.textContent = `Готово: ${bs.source}${t} + перевод активных наушников`;
    } else {
      syncBar.textContent = "YouTube · Яндекс Музыка · Телефон";
      desc.textContent = "Пауза на ПК, перевод наушников и открытие трека на телефоне";
    }
  }

  function renderVolume(force = false) {
    if (!force && (state.draggingVolume || Date.now() < state.volumeIgnoreUntil)) {
      return;
    }
    const raw = state.media.system_volume ?? 50;
    const clamped = Math.max(0, Math.min(100, Math.round(raw)));
    const muted = Boolean(state.media.muted);
    $("sys-volume-val").textContent = muted ? "MUTE" : `${clamped}%`;
    $("mute-btn").textContent = muted ? "Вкл" : "Mute";
    $("mute-btn").className = muted ? "btn btn-danger" : "btn btn-soft";

    const slider = $("sys-volume");
    if (slider) {
      slider.value = clamped;
      slider.style.background = muted
        ? "var(--card-3)"
        : `linear-gradient(90deg, #6ee7b7 0%, #38bdf8 ${clamped * 0.6}%, #3b82f6 ${clamped}%, var(--card-3) ${clamped}%)`;
    }
  }

  function getUnifiedPlayers() {
    const list = [];
    for (const p of state.media.players || []) {
      list.push({ kind: "pc", key: `pc:${p.player_id}`, label: `ПК · ${p.name}`, player: p });
    }
    for (const dev of state.remoteDevices || []) {
      const did = String(dev.device_id || "");
      const isWin = did.startsWith("windows-");
      const isLinux = did.startsWith("linux-");
      const prefix = isWin ? "Win" : isLinux ? (dev.name || "ПК 2") : "Тел";
      for (const p of dev.players || []) {
        list.push({
          kind: "phone",
          key: `remote:${dev.device_id}:${p.player_id || "sys"}`,
          label: `${prefix} · ${p.name || (isWin ? "Windows" : isLinux ? "Linux" : "Android")}`,
          player: p,
          dev,
        });
      }
    }
    return list;
  }

  function paintSeekSlider(slider, val, max, isPhone) {
    const pct = max > 0 ? Math.max(0, Math.min(100, (val / max) * 100)) : 0;
    slider.style.background = isPhone
      ? `linear-gradient(90deg, #6ee7b7 0%, #38bdf8 ${pct * 0.6}%, #3b82f6 ${pct}%, rgba(255,255,255,0.12) ${pct}%)`
      : `linear-gradient(90deg, #facc15 0%, #fb923c ${pct * 0.6}%, #f472b6 ${pct}%, rgba(255,255,255,0.12) ${pct}%)`;
    const wrap = slider.closest(".timeline-wrap");
    if (wrap) {
      const timeEl = wrap.querySelector(".time-label");
      if (timeEl) timeEl.textContent = formatTime(val);
    }
  }

  function renderMedia(force = false) {
    renderVolume();
    if (!force && (state.seekingPlayer || state.pressingMedia || Date.now() < state.mediaIgnoreUntil)) {
      return;
    }

    const all = getUnifiedPlayers();
    const switcher = $("player-switcher");
    const body = $("hero-player-body");
    switcher.innerHTML = all.length ? `<span class="card-sub">${all.length} плеер(а)</span>` : "";

    if (!all.length) {
      body.innerHTML = `<div class="empty-state">Запусти YouTube, Яндекс Музыку, Spotify или VLC на ПК или телефоне</div>`;
      return;
    }

    const cards = all.map((item, idx) => {
      const p = item.player;
      const num = idx + 1;
      const isPlaying = p.status === "Playing";
      const isPhone = item.kind === "phone";

      const artRev = encodeURIComponent(p.art_rev || `${p.title || ""}_${p.artist || ""}`);
      const artSrc = !isPhone
        ? p.has_local_art
          ? `/api/media/art?player_id=${encodeURIComponent(p.player_id)}&rev=${artRev}${state.token ? `&token=${encodeURIComponent(state.token)}` : ""}`
          : p.art_url || ""
        : p.art_url || "";

      const coverHtml = artSrc
        ? `<div class="cover-art" style="width:56px;height:56px;border-radius:14px"><img src="${escapeHtml(artSrc)}" alt="" onerror="this.remove()" /></div>`
        : `<div class="cover-art" style="width:56px;height:56px;border-radius:14px">${ICONS.music}</div>`;

      const hasTimeline = p.length_ms > 0;
      const pos = Math.min(p.position_ms || 0, p.length_ms || 0);
      const pct = hasTimeline ? Math.round((pos / p.length_ms) * 100) : 0;

      const timelineHtml = hasTimeline
        ? isPhone
          ? `
            <div class="timeline-wrap">
              <span class="time-label">${formatTime(pos)}</span>
              <input
                type="range"
                class="glow-range is-phone"
                min="0"
                max="${p.length_ms}"
                value="${pos}"
                style="background: linear-gradient(90deg, #6ee7b7 0%, #38bdf8 ${pct * 0.6}%, #3b82f6 ${pct}%, rgba(255,255,255,0.12) ${pct}%)"
                data-remote-seek-id="${escapeHtml(item.dev.device_id)}"
                data-remote-seek-player="${escapeHtml(p.player_id || "")}"
              />
              <span class="time-label" style="text-align:right">${formatTime(p.length_ms)}</span>
            </div>
          `
          : `
            <div class="timeline-wrap">
              <span class="time-label">${formatTime(pos)}</span>
              <input
                type="range"
                class="glow-range is-phone"
                min="0"
                max="${p.length_ms}"
                value="${pos}"
                style="background: linear-gradient(90deg, #facc15 0%, #fb923c ${pct * 0.6}%, #f472b6 ${pct}%, rgba(255,255,255,0.12) ${pct}%)"
                data-seek-player="${escapeHtml(p.player_id)}"
              />
              <span class="time-label" style="text-align:right">${formatTime(p.length_ms)}</span>
            </div>
          `
        : "";

      const controlsHtml = isPhone
        ? `
          <div class="transport-row">
            <div class="transport-main">
              <button class="circle-btn" data-remote-media="previous" data-remote-id="${escapeHtml(item.dev.device_id)}" data-remote-player="${escapeHtml(p.player_id || "")}">${ICONS.prev}</button>
              <button class="circle-btn" data-remote-seek-rel="-10" data-remote-id="${escapeHtml(item.dev.device_id)}" data-remote-player="${escapeHtml(p.player_id || "")}">-10</button>
              <button class="play-fab ${isPlaying ? "playing" : ""}" style="width:42px;height:42px" data-remote-media="play_pause" data-remote-id="${escapeHtml(item.dev.device_id)}" data-remote-player="${escapeHtml(p.player_id || "")}">${isPlaying ? ICONS.pause : ICONS.play}</button>
              <button class="circle-btn" data-remote-seek-rel="10" data-remote-id="${escapeHtml(item.dev.device_id)}" data-remote-player="${escapeHtml(p.player_id || "")}">+10</button>
              <button class="circle-btn" data-remote-media="next" data-remote-id="${escapeHtml(item.dev.device_id)}" data-remote-player="${escapeHtml(p.player_id || "")}">${ICONS.next}</button>
            </div>
            <button class="btn btn-white" data-handoff-to-pc="1" data-remote-id="${escapeHtml(item.dev.device_id)}" data-p-name="${escapeHtml(p.name || "")}" data-p-title="${escapeHtml(p.title || "")}" data-p-artist="${escapeHtml(p.artist || "")}" data-p-pos="${Number(p.position_ms || 0)}">На ПК ↗</button>
          </div>
        `
        : `
          <div class="transport-row">
            <div class="transport-main">
              <button class="circle-btn" data-media="previous" data-player="${escapeHtml(p.player_id)}" ${p.can_go_previous ? "" : "disabled"}>${ICONS.prev}</button>
              <button class="circle-btn" data-seek-rel="-10" data-player="${escapeHtml(p.player_id)}">-10</button>
              <button class="play-fab ${isPlaying ? "playing" : ""}" style="width:42px;height:42px" data-media="play_pause" data-player="${escapeHtml(p.player_id)}">${isPlaying ? ICONS.pause : ICONS.play}</button>
              <button class="circle-btn" data-seek-rel="10" data-player="${escapeHtml(p.player_id)}">+10</button>
              <button class="circle-btn" data-media="next" data-player="${escapeHtml(p.player_id)}" ${p.can_go_next ? "" : "disabled"}>${ICONS.next}</button>
            </div>
            ${
              (state.remoteDevices || []).length > 0
                ? `<button class="btn btn-mint" data-handoff-player="${escapeHtml(p.player_id)}">На телефон ↗</button>`
                : ""
            }
          </div>
        `;

      return `
        <div class="player-item ${isPlaying ? "is-playing" : ""} ${isPhone ? "is-phone" : ""}">
          <div class="now-playing-box">
            ${coverHtml}
            <div class="track-meta">
              <span class="track-source ${isPhone ? "is-phone" : ""}">#${num} · ${escapeHtml(item.label)}</span>
              <div class="track-title" style="font-size:1.05rem">${escapeHtml(p.title || "Без названия")}</div>
              <div class="track-artist">${escapeHtml(p.artist || p.album || p.status)}</div>
            </div>
          </div>
          ${timelineHtml}
          ${controlsHtml}
        </div>
      `;
    });

    body.innerHTML = `<div class="players-stack">${cards.join("")}</div>`;
  }

  async function fetchPeersAudio() {
    try {
      const resp = await fetch("/api/peers/audio", { headers: authHeaders() });
      if (resp.ok) {
        const data = await resp.json();
        state.peerAudio = data.peers || [];
        renderAudio();
      }
    } catch {}
  }

  function renderExclusiveBtn() {
    const btn = $("bt-exclusive-btn");
    if (!btn) return;
    btn.textContent = state.exclusiveMode ? "1 устр: ВКЛ" : "1 устр: ВЫКЛ";
    btn.className = state.exclusiveMode ? "btn btn-mint" : "btn btn-soft";
  }

  function renderAudio() {
    renderExclusiveBtn();
    const list = $("bt-list");
    const pcDevices = state.audio.bluetooth_available ? state.audio.devices || [] : [];
    const phone = (state.remoteDevices || [])[0] || null;
    const phoneDevices = phone ? phone.audio_devices || [] : [];
    const peers = state.peerAudio || [];

    // Merge all gadgets across PC, Phone, and LAN Peers into ONE clean unified list (deduped by MAC)
    const map = new Map();
    const ensure = (mac, name) => {
      const key = mac.toUpperCase();
      if (!map.has(key)) {
        map.set(key, {
          mac,
          name,
          battery: null,
          onPc: false,
          onPhone: false,
          onPeers: [],
        });
      }
      return map.get(key);
    };

    for (const d of pcDevices) {
      const entry = ensure(d.mac, d.name);
      entry.onPc = Boolean(d.connected);
      if (d.battery !== null && d.battery !== undefined) entry.battery = d.battery;
    }
    for (const d of phoneDevices) {
      const entry = ensure(d.mac, d.name);
      entry.onPhone = Boolean(d.connected);
      if (entry.battery === null && d.battery !== null && d.battery !== undefined) entry.battery = d.battery;
    }
    for (const peer of peers) {
      for (const d of peer.devices || []) {
        const entry = ensure(d.mac, d.name);
        if (d.connected) entry.onPeers.push(peer);
        if (entry.battery === null && d.battery !== null && d.battery !== undefined) entry.battery = d.battery;
      }
    }

    const items = Array.from(map.values()).sort((a, b) => a.name.localeCompare(b.name));
    if (!items.length) {
      list.innerHTML = `<div class="empty-state" style="grid-column:1/-1">Нет сопряжённых наушников Bluetooth</div>`;
      return;
    }

    list.innerHTML = items
      .map((item, idx) => {
        const isConnected = item.onPc || item.onPhone || item.onPeers.length > 0;
        const connectedPlaces = [];
        if (item.onPc) connectedPlaces.push("ПК");
        if (item.onPhone) connectedPlaces.push("Телефон");
        for (const pr of item.onPeers) connectedPlaces.push(pr.name);
        const whereText = connectedPlaces.length ? `На: ${connectedPlaces.join(" + ")}` : "Отключено";

        // Clean 1-line destination buttons to transfer/connect/disconnect
        const btns = [];
        if (item.onPc) {
          btns.push(`<button class="btn btn-danger btn-flex" data-bt="disconnect" data-mac="${escapeHtml(item.mac)}">Откл</button>`);
        } else if (item.onPhone && phone) {
          btns.push(`<button class="btn btn-white btn-flex" data-transfer="to_pc" data-mac="${escapeHtml(item.mac)}" data-target="${escapeHtml(phone.device_id)}">На ПК</button>`);
        } else if (item.onPeers.length > 0) {
          btns.push(`<button class="btn btn-white btn-flex" data-bt-handoff="${escapeHtml(item.mac)}" data-from-peer="${escapeHtml(item.onPeers[0].base_url)}">На ПК</button>`);
        } else {
          btns.push(`<button class="btn btn-white btn-flex" data-bt="connect" data-mac="${escapeHtml(item.mac)}">На ПК</button>`);
        }

        if (phone) {
          if (item.onPhone && !item.onPc) {
            btns.push(`<button class="btn btn-danger btn-flex" data-remote-cmd="audio" data-remote-id="${escapeHtml(phone.device_id)}" data-action="disconnect" data-mac="${escapeHtml(item.mac)}">Откл тел</button>`);
          } else {
            btns.push(`<button class="btn btn-mint btn-flex" data-transfer="to_phone" data-mac="${escapeHtml(item.mac)}" data-target="${escapeHtml(phone.device_id)}">На тел</button>`);
          }
        }

        return `
          <div class="bt-dial-tile ${isConnected ? "active" : "offline"}">
            ${buildBatteryCircle(item.battery, isConnected, idx)}
            <div class="bt-tile-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</div>
            <span class="bt-where-pill ${isConnected ? "connected" : ""}">${escapeHtml(whereText)}</span>
            <div class="pill-btn-row">${btns.join("")}</div>
          </div>
        `;
      })
      .join("");
  }

  function renderClipboard(payload) {
    if (!payload) return;
    const input = $("clip-input");
    const imgWrap = $("clip-image-wrap");
    const imgEl = $("clip-image-preview");
    const dlEl = $("clip-image-dl");

    $("clip-source").textContent = payload.source_name ? `Последнее от ${payload.source_name}` : "Синхронизация между устройствами";

    if (payload.kind === "image" && payload.image_rev) {
      const imgUrl = `/api/clipboard/image?rev=${encodeURIComponent(payload.image_rev)}${state.token ? `&token=${encodeURIComponent(state.token)}` : ""}`;
      imgEl.src = imgUrl;
      dlEl.href = imgUrl;
      imgWrap.classList.remove("hidden");
      return;
    }

    imgWrap.classList.add("hidden");
    if (document.activeElement !== input) {
      input.value = payload.text || "";
    }
    if (payload.text && !state.clipboardHistory.includes(payload.text)) {
      state.clipboardHistory.unshift(payload.text);
      state.clipboardHistory = state.clipboardHistory.slice(0, 5);
      $("clip-history").innerHTML = state.clipboardHistory
        .map((txt, idx) => `<button class="chip" data-clip-idx="${idx}">${escapeHtml(txt)}</button>`)
        .join("");
    }
  }

  function renderFiles() {
    $("files-count").textContent = `${state.files.length} файл(ов)`;
    const list = $("files-list");
    if (!state.files.length) {
      list.innerHTML = `<div class="empty-state">Пока нет переданных файлов</div>`;
      return;
    }
    list.innerHTML = state.files
      .map((f) => {
        const dlUrl = `/api/files/${encodeURIComponent(f.id)}/download${state.token ? `?token=${encodeURIComponent(state.token)}` : ""}`;
        const ts = formatTimestamp(f.created_at);
        return `
          <div class="file-pill">
            <div class="file-meta">
              <div class="file-name">${escapeHtml(f.name)}</div>
              <div class="file-size">${formatBytes(f.size)} · ${escapeHtml(f.sender)}${ts ? ` · ${ts}` : ""}</div>
            </div>
            <div style="display:flex;gap:6px">
              <button class="btn btn-soft" data-file-copy="${escapeHtml(f.id)}" title="Скопировать файл в буфер (Ctrl+V)">Копир.</button>
              <a class="btn btn-white" style="text-decoration:none" href="${dlUrl}" download="${escapeHtml(f.name)}">Скачать</a>
              <button class="btn btn-danger" data-file-del="${escapeHtml(f.id)}">✕</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderAi() {
    const ai = state.ai || { configured: false, model: "gemini-3.5-flash-lite", voice: "Kore", messages: [] };
    const statusEl = $("ai-status");
    const cfgBar = $("ai-config-bar");
    const modelInput = $("ai-model-input");
    const voiceSelect = $("ai-voice-select");
    const box = $("ai-messages");

    if (voiceSelect) {
      // Append any custom local Piper .onnx voices (e.g. Jarvis) automatically
      const customVoices = ai.custom_voices || [];
      voiceSelect.querySelectorAll("option[data-custom='1']").forEach((o) => o.remove());
      for (const cv of customVoices) {
        const opt = document.createElement("option");
        opt.value = cv.id;
        opt.textContent = cv.label;
        opt.dataset.custom = "1";
        voiceSelect.appendChild(opt);
      }
      if (ai.voice && document.activeElement !== voiceSelect) {
        const hasOpt = Array.from(voiceSelect.options).some((o) => o.value === ai.voice);
        if (hasOpt) voiceSelect.value = ai.voice;
      }
    }

    if (statusEl) {
      statusEl.textContent = ai.configured
        ? `${ai.model || "gemini-3.5-flash-lite"} · Готов · Общий чат ПК ↔ Телефон`
        : "Нужен Gemini API-ключ (нажми «Ключ API» справа)";
    }
    if (modelInput && document.activeElement !== modelInput && ai.model) {
      modelInput.value = ai.model;
    }
    const fishVoiceInput = $("ai-fish-voice-input");
    if (fishVoiceInput && document.activeElement !== fishVoiceInput && ai.fish_voice_id) {
      fishVoiceInput.value = ai.fish_voice_id;
    }
    if (cfgBar && !ai.configured && !cfgBar.dataset.userToggled) {
      cfgBar.classList.remove("hidden");
    }

    const msgs = ai.messages || [];
    if (!msgs.length && !state.aiBusy) {
      box.innerHTML = `<div class="empty-state">Скажи или напиши команду — например: «перекинь наушники на телефон», «громкость 40%» или «прикрепи файл из буфера»</div>`;
      return;
    }

    if (state.aiSpeaking) {
      return;
    }

    const htmlParts = msgs.map((m) => {
      const isUser = m.role === "user";
      const ts = formatTimestamp(m.timestamp);
      const actionsHtml = (m.actions || []).length
        ? `<div class="ai-actions-row">${m.actions.map((a) => `<span class="ai-action-pill">✓ ${escapeHtml(a)}</span>`).join("")}</div>`
        : "";
      const speakBtnHtml = !isUser
        ? `<button type="button" class="ai-copy-btn" data-ai-speak="${escapeHtml(m.id)}" title="Озвучить">${ICONS.speak}</button>`
        : "";
      return `<div class="ai-msg-wrap ${isUser ? "user" : "assistant"}" data-ai-msg-id="${escapeHtml(m.id)}"><div class="ai-msg ${isUser ? "user" : "assistant"}"><div class="ai-msg-meta"><span>${escapeHtml(m.source || (isUser ? "Вы" : "Gemini"))}${ts ? ` · ${ts}` : ""}</span></div><div class="ai-msg-text">${escapeHtml(m.text || "")}</div>${actionsHtml}</div><div class="ai-msg-footer"><button type="button" class="ai-copy-btn" data-ai-copy="${escapeHtml(m.id)}" title="Копировать">${ICONS.copy}</button>${speakBtnHtml}</div></div>`;
    });

    if (state.aiBusy) {
      htmlParts.push(
        `<div class="ai-msg-wrap assistant"><div class="ai-msg assistant"><div class="ai-msg-meta"><span>Gemini</span></div><div class="ai-thinking"><span>Думает</span><span class="ai-thinking-dots"><span></span><span></span><span></span></span></div></div></div>`
      );
    }

    box.innerHTML = htmlParts.join("");
    box.scrollTop = box.scrollHeight;
  }

  function renderPeers() {
    const list = $("peers-list");
    const items = [];
    for (const dev of state.remoteDevices || []) {
      const did = String(dev.device_id || "");
      const isWin = did.startsWith("windows-");
      const isLinux = did.startsWith("linux-");
      const role = isWin ? "Windows-агент" : isLinux ? "Linux-агент" : "Android-приложение";
      items.push(`
        <div class="peer-tile">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>${escapeHtml(dev.name || (isWin ? "Windows" : isLinux ? "Linux ПК" : "Android"))}</strong>
            <span class="dot dot-on"></span>
          </div>
          <div class="card-sub">${role} · Подключено</div>
        </div>
      `);
    }
    for (const p of state.peers || []) {
      const url = `http://${p.ip}:${p.http_port}`;
      items.push(`
        <div class="peer-tile">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>${escapeHtml(p.name)}</strong>
            <span class="dot dot-on"></span>
          </div>
          <div class="card-sub" style="font-family:monospace">${escapeHtml(url)}</div>
          <a class="btn btn-soft" style="text-decoration:none" href="${escapeHtml(url)}" target="_blank">Открыть ↗</a>
        </div>
      `);
    }
    if (!items.length) {
      list.innerHTML = `<div class="empty-state" style="grid-column:1/-1">Другие устройства пока не подключены</div>`;
      return;
    }
    list.innerHTML = items.join("");
  }

  async function sendMediaCommand(action, playerId = "", value = null) {
    await fetch("/api/media/command", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ action, player_id: playerId, value }),
    });
  }

  async function sendBluetoothCommand(action, mac) {
    showToast("Bluetooth...");
    const resp = await fetch("/api/audio/command", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ action, mac }),
    });
    const data = await resp.json();
    if (data.state) {
      state.audio = data.state;
      renderAudio();
    }
    showToast(data.ok ? "Готово" : data.message || "Ошибка Bluetooth");
  }

  async function transferHeadphones(direction, mac, targetId = "") {
    showToast(direction === "to_pc" ? "Перевожу на ПК..." : "Перевожу на телефон...");
    const resp = await fetch("/api/audio/transfer", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ direction, mac, target_id: targetId }),
    });
    const data = await resp.json();
    if (data.state) {
      state.audio = data.state;
      renderAudio();
    }
    showToast(data.message || (data.ok ? "Готово" : "Ошибка"));
  }

  function uploadFile(file) {
    return new Promise((resolve, reject) => {
      const wrap = $("upload-progress-wrap");
      wrap.classList.remove("hidden");
      $("upload-filename").textContent = file.name;
      $("upload-percent").textContent = "0%";
      $("upload-bar").style.width = "0%";

      const xhr = new XMLHttpRequest();
      const params = new URLSearchParams({ filename: file.name, sender: "ПК" });
      if (state.token) params.set("token", state.token);
      xhr.open("POST", `/api/files/upload?${params.toString()}`);
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable) {
          const pct = Math.round((ev.loaded / ev.total) * 100);
          $("upload-percent").textContent = `${pct}%`;
          $("upload-bar").style.width = `${pct}%`;
        }
      };
      xhr.onload = () => {
        wrap.classList.add("hidden");
        if (xhr.status >= 200 && xhr.status < 300) {
          showToast(`Отправлено: ${file.name}`);
          resolve();
        } else {
          showToast("Ошибка загрузки");
          reject(new Error(xhr.statusText));
        }
      };
      xhr.onerror = () => {
        wrap.classList.add("hidden");
        showToast("Сетевая ошибка");
        reject(new Error("Network error"));
      };
      xhr.send(file);
    });
  }

  function connectWS() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const query = state.token ? `?token=${encodeURIComponent(state.token)}` : "";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws${query}`);
    state.ws = ws;

    ws.onopen = () => {
      $("ws-dot").className = "dot dot-on";
      $("ws-text").textContent = "Онлайн";
    };

    ws.onclose = () => {
      $("ws-dot").className = "dot dot-off";
      $("ws-text").textContent = "Офлайн";
      setTimeout(connectWS, 2000);
    };

    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      const p = msg.payload || {};
      if (msg.type === "hello") {
        state.device = p.device;
        state.peers = p.peers || [];
        state.files = p.files || [];
        state.media = p.media || state.media;
        state.audio = p.audio || state.audio;
        state.remoteDevices = p.remote_devices || [];
        state.browserState = p.browser_state || null;
        if (typeof p.exclusive_mode === "boolean") state.exclusiveMode = p.exclusive_mode;
        if (p.ai) state.ai = p.ai;
        renderDeviceInfo();
        renderHandoffCard();
        renderMedia();
        renderAudio();
        renderClipboard(p.clipboard);
        renderFiles();
        renderAi();
        renderPeers();
        fetchPeersAudio();
      } else if (msg.type === "ai.state") {
        state.ai = p;
        renderAi();
        maybeSpeakLatestAi(p);
      } else if (msg.type === "exclusive.state") {
        state.exclusiveMode = Boolean(p.enabled);
        renderExclusiveBtn();
      } else if (msg.type === "browser.state") {
        state.browserState = p;
        renderHandoffCard();
      } else if (msg.type === "remote.state") {
        state.remoteDevices = p.devices || [];
        renderHandoffCard();
        renderMedia();
        renderAudio();
        renderPeers();
      } else if (msg.type === "peers.update") {
        state.peers = p.peers || [];
        renderPeers();
        fetchPeersAudio();
      } else if (msg.type === "clipboard.update") {
        renderClipboard(p);
      } else if (msg.type === "file.added") {
        state.files = [p, ...state.files.filter((f) => f.id !== p.id)];
        renderFiles();
      } else if (msg.type === "file.deleted") {
        state.files = state.files.filter((f) => f.id !== p.id);
        renderFiles();
      } else if (msg.type === "media.state") {
        state.media = p;
        renderMedia();
      } else if (msg.type === "audio.state") {
        state.audio = p;
        renderAudio();
      }
    };
  }

  // Hotkeys Modal + Keyboard Shortcuts
  const hkModal = $("hotkeys-modal");
  $("hotkeys-btn").addEventListener("click", () => hkModal.classList.toggle("hidden"));
  $("hotkeys-close-btn").addEventListener("click", () => hkModal.classList.add("hidden"));
  hkModal.addEventListener("click", (e) => {
    if (e.target === hkModal) hkModal.classList.add("hidden");
  });

  function getPrimaryPlayer() {
    const all = getUnifiedPlayers();
    if (!all.length) return null;
    return all.find((x) => x.player.status === "Playing") || all[0];
  }

  function triggerPrimaryMediaAction(action, value = null) {
    const target = getPrimaryPlayer();
    if (!target) {
      showToast("Нет активных плееров");
      return;
    }
    if (target.kind === "pc") {
      sendMediaCommand(action, target.player.player_id, value);
    } else {
      fetch("/api/remote/command", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          target_id: target.dev.device_id,
          kind: "media",
          action,
          mac: target.player.player_id || "",
          value,
        }),
      });
    }
  }

  document.addEventListener("keydown", async (e) => {
    const tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || (e.target && e.target.isContentEditable)) {
      if (e.key === "Escape") e.target.blur();
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    const key = e.key.toLowerCase();

    if (e.key === "?" || (e.shiftKey && e.key === "/")) {
      e.preventDefault();
      hkModal.classList.toggle("hidden");
      return;
    }
    if (e.key === "Escape") {
      hkModal.classList.add("hidden");
      return;
    }
    if (e.code === "Space" || key === "k" || key === "л") {
      e.preventDefault();
      triggerPrimaryMediaAction("play_pause");
      showToast("Пауза / Играть");
      return;
    }
    if ((e.shiftKey && e.key === "ArrowLeft") || key === "p" || key === "з") {
      e.preventDefault();
      triggerPrimaryMediaAction("previous");
      showToast("Предыдущий трек");
      return;
    }
    if ((e.shiftKey && e.key === "ArrowRight") || key === "n" || key === "т") {
      e.preventDefault();
      triggerPrimaryMediaAction("next");
      showToast("Следующий трек");
      return;
    }
    if (e.key === "ArrowLeft" || key === "j" || key === "о") {
      e.preventDefault();
      triggerPrimaryMediaAction("seek_relative", -10);
      showToast("-10 сек");
      return;
    }
    if (e.key === "ArrowRight" || key === "l" || key === "д") {
      e.preventDefault();
      triggerPrimaryMediaAction("seek_relative", 10);
      showToast("+10 сек");
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      applyVolume((state.media.system_volume ?? 50) + 5, true);
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      applyVolume((state.media.system_volume ?? 50) - 5, true);
      return;
    }
    if (key === "m" || key === "ь") {
      e.preventDefault();
      sendMediaCommand("mute");
      showToast("Mute");
      return;
    }
    if (key === "h" || key === "р") {
      e.preventDefault();
      $("handoff-phone-btn").click();
      return;
    }
    if (key === "g" || key === "п") {
      e.preventDefault();
      const phone = (state.remoteDevices || [])[0];
      if (!phone) {
        showToast("Телефон не подключён");
        return;
      }
      const pPlayer = (phone.players || [])[0];
      const activeBt = (phone.audio_devices || []).find((d) => d.connected);
      showToast("Перевожу с телефона на ПК...");
      const resp = await fetch("/api/handoff", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          target: "pc",
          target_id: phone.device_id,
          player_name: pPlayer ? pPlayer.name : "",
          title: pPlayer ? pPlayer.title : "",
          artist: pPlayer ? pPlayer.artist : "",
          position_ms: pPlayer ? Number(pPlayer.position_ms || 0) : 0,
          mac: activeBt ? activeBt.mac : "",
        }),
      });
      const data = await resp.json();
      showToast(data.message || "Переведено на ПК");
      return;
    }
    if (key === "s" || key === "ы") {
      e.preventDefault();
      const pcDevs = (state.audio && state.audio.devices) || [];
      const phone = (state.remoteDevices || [])[0];
      const phoneDevs = (phone && phone.audio_devices) || [];
      const pcActive = pcDevs.find((d) => d.connected);
      const phoneActive = phoneDevs.find((d) => d.connected);
      if (pcActive && phone) {
        transferHeadphones("to_phone", pcActive.mac, phone.device_id);
      } else if (phoneActive && phone) {
        transferHeadphones("to_pc", phoneActive.mac, phone.device_id);
      } else if (pcDevs[0]) {
        sendBluetoothCommand("connect", pcDevs[0].mac);
      } else {
        showToast("Нет доступных наушников");
      }
      return;
    }
    if (["1", "2", "3"].includes(e.key)) {
      const idx = Number(e.key) - 1;
      const devs = (state.audio && state.audio.devices) || [];
      const dev = devs[idx];
      if (dev) {
        e.preventDefault();
        sendBluetoothCommand(dev.connected ? "disconnect" : "connect", dev.mac);
      }
      return;
    }
    if ((key === "v" || key === "м") && !e.repeat) {
      e.preventDefault();
      startPushToTalk();
      return;
    }
  });

  document.addEventListener("keyup", (e) => {
    const key = e.key.toLowerCase();
    if (key === "v" || key === "м") {
      stopPushToTalk();
    }
  });

  // Player switcher & transport
  $("player-switcher").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-select-player]");
    if (!btn) return;
    state.selectedPlayerKey = btn.dataset.selectPlayer;
    renderMedia();
  });

  $("hero-player-body").addEventListener("pointerdown", (e) => {
    const slider = e.target.closest("[data-seek-player], [data-remote-seek-id]");
    if (slider) {
      state.seekingPlayer = slider.dataset.seekPlayer || slider.dataset.remoteSeekId;
      return;
    }
    if (e.target.closest("button")) {
      state.pressingMedia = true;
    }
  });

  // Instant 60fps progress bar & time update while dragging player timeline sliders!
  $("hero-player-body").addEventListener("input", (e) => {
    const slider = e.target.closest(".glow-range");
    if (!slider) return;
    const isPhone = slider.hasAttribute("data-remote-seek-id");
    paintSeekSlider(slider, Number(slider.value), Number(slider.max), isPhone);
  });

  $("hero-player-body").addEventListener("click", async (e) => {
    state.pressingMedia = false;

    const remoteSeekRel = e.target.closest("[data-remote-seek-rel]");
    if (remoteSeekRel) {
      const deltaSec = Number(remoteSeekRel.dataset.remoteSeekRel);
      const card = remoteSeekRel.closest(".player-item");
      const slider = card && card.querySelector(".glow-range");
      if (slider) {
        const nextVal = Math.max(0, Math.min(Number(slider.max), Number(slider.value) + deltaSec * 1000));
        slider.value = nextVal;
        paintSeekSlider(slider, nextVal, Number(slider.max), true);
      }
      state.mediaIgnoreUntil = Date.now() + 650;
      await fetch("/api/remote/command", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          target_id: remoteSeekRel.dataset.remoteId,
          kind: "media",
          action: "seek_relative",
          mac: remoteSeekRel.dataset.remotePlayer || "",
          value: deltaSec,
        }),
      });
      return;
    }

    const remoteBtn = e.target.closest("[data-remote-media]");
    if (remoteBtn) {
      if (remoteBtn.dataset.remoteMedia === "play_pause") {
        const nowPlaying = !remoteBtn.classList.contains("playing");
        remoteBtn.classList.toggle("playing", nowPlaying);
        remoteBtn.innerHTML = nowPlaying ? ICONS.pause : ICONS.play;
        state.mediaIgnoreUntil = Date.now() + 650;
      }
      await fetch("/api/remote/command", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          target_id: remoteBtn.dataset.remoteId,
          kind: "media",
          action: remoteBtn.dataset.remoteMedia,
          mac: remoteBtn.dataset.remotePlayer || "",
        }),
      });
      return;
    }

    const handoffToPcBtn = e.target.closest("[data-handoff-to-pc]");
    if (handoffToPcBtn) {
      const phone = (state.remoteDevices || [])[0];
      const activePhoneBt = phone && (phone.audio_devices || []).find((d) => d.connected);
      showToast("Перевожу плеер с телефона на ПК...");
      const resp = await fetch("/api/handoff", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          target: "pc",
          target_id: handoffToPcBtn.dataset.remoteId || "",
          player_name: handoffToPcBtn.dataset.pName || "",
          title: handoffToPcBtn.dataset.pTitle || "",
          artist: handoffToPcBtn.dataset.pArtist || "",
          position_ms: Number(handoffToPcBtn.dataset.pPos || 0),
          mac: activePhoneBt ? activePhoneBt.mac : "",
        }),
      });
      const data = await resp.json();
      showToast(data.message || (data.ok ? "Открыто на ПК" : "Ошибка"));
      return;
    }

    const handoffBtn = e.target.closest("[data-handoff-player]");
    if (handoffBtn) {
      showToast("Перевожу на телефон...");
      const resp = await fetch("/api/handoff", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ target: "phone", player_id: handoffBtn.dataset.handoffPlayer }),
      });
      const data = await resp.json();
      showToast(data.message || (data.ok ? "Открыто на телефоне" : "Ошибка"));
      return;
    }

    const btn = e.target.closest("[data-media]");
    if (btn) {
      // Instant optimistic UI toggle (0ms response!)
      if (btn.dataset.media === "play_pause") {
        const nowPlaying = !btn.classList.contains("playing");
        btn.classList.toggle("playing", nowPlaying);
        btn.innerHTML = nowPlaying ? ICONS.pause : ICONS.play;
        const card = btn.closest(".player-item");
        if (card) card.classList.toggle("is-playing", nowPlaying);
        const targetPlayer = (state.media.players || []).find((p) => p.player_id === btn.dataset.player);
        if (targetPlayer) targetPlayer.status = nowPlaying ? "Playing" : "Paused";
        state.mediaIgnoreUntil = Date.now() + 650;
      }
      sendMediaCommand(btn.dataset.media, btn.dataset.player);
      return;
    }

    const seekBtn = e.target.closest("[data-seek-rel]");
    if (seekBtn) {
      const deltaSec = Number(seekBtn.dataset.seekRel);
      const card = seekBtn.closest(".player-item");
      const slider = card && card.querySelector(".glow-range");
      if (slider) {
        const nextVal = Math.max(0, Math.min(Number(slider.max), Number(slider.value) + deltaSec * 1000));
        slider.value = nextVal;
        paintSeekSlider(slider, nextVal, Number(slider.max), false);
      }
      state.mediaIgnoreUntil = Date.now() + 650;
      sendMediaCommand("seek_relative", seekBtn.dataset.player, deltaSec);
    }
  });

  $("hero-player-body").addEventListener("change", async (e) => {
    const rSlider = e.target.closest("[data-remote-seek-id]");
    if (rSlider) {
      state.seekingPlayer = null;
      state.mediaIgnoreUntil = Date.now() + 800;
      paintSeekSlider(rSlider, Number(rSlider.value), Number(rSlider.max), true);
      await fetch("/api/remote/command", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          target_id: rSlider.dataset.remoteSeekId,
          kind: "media",
          action: "set_position",
          mac: rSlider.dataset.remoteSeekPlayer || "",
          value: Number(rSlider.value),
        }),
      });
      return;
    }
    const slider = e.target.closest("[data-seek-player]");
    if (!slider) return;
    state.seekingPlayer = null;
    state.mediaIgnoreUntil = Date.now() + 800;
    paintSeekSlider(slider, Number(slider.value), Number(slider.max), false);
    sendMediaCommand("set_position", slider.dataset.seekPlayer, Number(slider.value));
  });

  window.addEventListener("pointerup", () => {
    state.pressingMedia = false;
    state.seekingPlayer = null;
  });

  // Smooth Volume Controls (any value 0-100 + -5/+5 buttons, zero WS snap-back lag!)
  let volTimer = null;
  function applyVolume(nextVal, immediate = false) {
    const val = Math.max(0, Math.min(100, Math.round(nextVal)));
    state.media.system_volume = val;
    state.media.muted = false;
    state.volumeIgnoreUntil = Date.now() + 700;
    renderVolume(true);
    clearTimeout(volTimer);
    if (immediate) {
      sendMediaCommand("system_volume", "", val);
    } else {
      volTimer = setTimeout(() => sendMediaCommand("system_volume", "", val), 100);
    }
  }

  const volSlider = $("sys-volume");
  volSlider.addEventListener("pointerdown", () => {
    state.draggingVolume = true;
  });
  volSlider.addEventListener("input", (e) => {
    applyVolume(Number(e.target.value), false);
  });
  volSlider.addEventListener("change", (e) => {
    state.draggingVolume = false;
    applyVolume(Number(e.target.value), true);
  });
  window.addEventListener("pointerup", () => {
    state.draggingVolume = false;
  });

  $("vol-minus-btn").addEventListener("click", () => applyVolume((state.media.system_volume ?? 50) - 5, true));
  $("vol-plus-btn").addEventListener("click", () => applyVolume((state.media.system_volume ?? 50) + 5, true));

  $("mute-btn").addEventListener("click", () => sendMediaCommand("mute"));

  // Unified Handoff button
  $("handoff-phone-btn").addEventListener("click", async () => {
    showToast("Перевожу плеер и наушники...");
    const resp = await fetch("/api/handoff", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ target: "phone" }),
    });
    const data = await resp.json();
    showToast(data.message || (data.ok ? "Готово" : "Ошибка"));
  });

  // Bluetooth dials actions
  $("bt-list").addEventListener("click", async (e) => {
    const handoffPeer = e.target.closest("[data-bt-handoff]");
    if (handoffPeer) {
      showToast("Перехватываю с другого ПК...");
      const resp = await fetch("/api/audio/command", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          action: "handoff",
          mac: handoffPeer.dataset.btHandoff,
          from_peer_url: handoffPeer.dataset.fromPeer,
        }),
      });
      const data = await resp.json();
      if (data.state) state.audio = data.state;
      await fetchPeersAudio();
      renderAudio();
      showToast(data.ok ? "Перехвачено на ПК" : data.message || "Ошибка");
      return;
    }
    const tr = e.target.closest("[data-transfer]");
    if (tr) {
      transferHeadphones(tr.dataset.transfer, tr.dataset.mac, tr.dataset.target || "");
      return;
    }
    const rcmd = e.target.closest("[data-remote-cmd]");
    if (rcmd) {
      await fetch("/api/remote/command", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          target_id: rcmd.dataset.remoteId,
          kind: rcmd.dataset.remoteCmd,
          action: rcmd.dataset.action,
          mac: rcmd.dataset.mac || "",
        }),
      });
      showToast("Команда отправлена на телефон");
      return;
    }
    const bt = e.target.closest("[data-bt]");
    if (bt) sendBluetoothCommand(bt.dataset.bt, bt.dataset.mac);
  });

  $("bt-exclusive-btn").addEventListener("click", async () => {
    const next = !state.exclusiveMode;
    state.exclusiveMode = next;
    renderExclusiveBtn();
    await fetch("/api/audio/exclusive", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ enabled: next }),
    });
    showToast(next ? "JBL: режим 1 устройства включён" : "JBL: режим 1 устройства выключен");
  });

  $("bt-refresh-btn").addEventListener("click", async () => {
    const resp = await fetch("/api/audio/devices", { headers: authHeaders() });
    state.audio = await resp.json();
    await fetchPeersAudio();
    renderAudio();
    showToast("Bluetooth обновлён");
  });

  // Quick URL opener
  async function openMediaUrl(target) {
    const input = $("media-url-input");
    const url = input.value.trim();
    if (!url) return;
    const resp = await fetch("/api/media/open_url", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ url, target }),
    });
    if (resp.ok) {
      input.value = "";
      showToast(target === "phone" ? "Открыто на телефоне" : "Открыто на ПК");
    } else {
      showToast("Нужна http/https ссылка");
    }
  }
  $("open-media-url-form").addEventListener("submit", (e) => {
    e.preventDefault();
    openMediaUrl("pc");
  });
  $("open-url-phone-btn").addEventListener("click", () => openMediaUrl("phone"));

  // Clipboard
  $("clip-send-btn").addEventListener("click", async () => {
    await fetch("/api/clipboard", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ text: $("clip-input").value, source_name: "ПК" }),
    });
    showToast("Буфер отправлен");
  });
  $("clip-copy-btn").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("clip-input").value);
      showToast("Скопировано");
    } catch {
      $("clip-input").select();
      document.execCommand("copy");
      showToast("Скопировано");
    }
  });
  $("clip-history").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-clip-idx]");
    if (chip) $("clip-input").value = state.clipboardHistory[Number(chip.dataset.clipIdx)] || "";
  });

  // Paste files (Ctrl+V into files section or non-image files) OR paste images into shared clipboard
  async function pasteFilesFromSystemClipboard() {
    const resp = await fetch("/api/files/paste_from_clipboard", {
      method: "POST",
      headers: authHeaders(),
    });
    const data = await resp.json();
    if (data.ok && data.count > 0) {
      showToast(`Прикреплено из буфера: ${data.count}`);
    } else {
      showToast("В буфере нет файла");
    }
  }

  document.addEventListener("paste", async (e) => {
    const inFilesSection = Boolean(
      (e.target && e.target.closest && e.target.closest('[data-section="files"]')) ||
      (document.activeElement && document.activeElement.closest && document.activeElement.closest('[data-section="files"]'))
    );
    const clipFiles = Array.from((e.clipboardData && e.clipboardData.files) || []);
    const items = Array.from((e.clipboardData && e.clipboardData.items) || []);
    const nonImageFiles = clipFiles.filter((f) => !f.type || !f.type.startsWith("image/"));

    if (inFilesSection) {
      e.preventDefault();
      if (clipFiles.length > 0) {
        for (const f of clipFiles) await uploadFile(f);
      } else {
        await pasteFilesFromSystemClipboard();
      }
      return;
    }

    if (nonImageFiles.length > 0) {
      e.preventDefault();
      for (const f of clipFiles) await uploadFile(f);
      return;
    }

    for (const item of items) {
      if (item.type && item.type.startsWith("image/")) {
        const blob = item.getAsFile();
        if (!blob) continue;
        e.preventDefault();
        await fetch("/api/clipboard/image?sender=Web", {
          method: "POST",
          headers: authHeaders({ "Content-Type": blob.type || "image/png" }),
          body: blob,
        });
        showToast("Фото отправлено в общий буфер");
        return;
      }
    }
  });

  // Files
  const dz = $("drop-zone");
  const filesPasteBtn = $("files-paste-btn");
  if (filesPasteBtn) {
    filesPasteBtn.addEventListener("click", () => pasteFilesFromSystemClipboard());
  }
  const filesClearBtn = $("files-clear-btn");
  if (filesClearBtn) {
    filesClearBtn.addEventListener("click", async () => {
      if (!state.files.length) {
        showToast("Список файлов пуст");
        return;
      }
      const resp = await fetch("/api/files", { method: "DELETE", headers: authHeaders() });
      const data = await resp.json();
      showToast(`Удалено файлов: ${data.deleted || 0}`);
    });
  }
  $("file-input").addEventListener("change", async (e) => {
    for (const f of Array.from(e.target.files)) await uploadFile(f);
    e.target.value = "";
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", async (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    for (const f of Array.from(e.dataTransfer.files)) await uploadFile(f);
  });
  $("files-list").addEventListener("click", async (e) => {
    const copyBtn = e.target.closest("[data-file-copy]");
    if (copyBtn) {
      const resp = await fetch(`/api/files/${encodeURIComponent(copyBtn.dataset.fileCopy)}/copy`, {
        method: "POST",
        headers: authHeaders(),
      });
      const data = await resp.json();
      showToast(data.ok ? `Скопировано: ${data.name}` : "Не удалось скопировать файл");
      return;
    }
    const btn = e.target.closest("[data-file-del]");
    if (!btn) return;
    await fetch(`/api/files/${encodeURIComponent(btn.dataset.fileDel)}`, { method: "DELETE", headers: authHeaders() });
    showToast("Файл удалён");
  });

  // Gemini AI Assistant + Voice Replies (TTS) with Live Karaoke Word Highlighting
  let currentTtsAudio = null;
  let currentTtsUrl = "";
  let currentTtsRaf = null;
  let activeHighlightEl = null;

  function clearHighlight() {
    if (currentTtsRaf) {
      cancelAnimationFrame(currentTtsRaf);
      currentTtsRaf = null;
    }
    if (activeHighlightEl) {
      activeHighlightEl.classList.remove("is-speaking");
      activeHighlightEl.querySelectorAll(".ai-word").forEach((sp) => {
        sp.classList.remove("spoken", "active");
      });
      activeHighlightEl = null;
    }
  }

  function prepareKaraokeWords(msgId) {
    clearHighlight();
    if (!msgId) return null;
    const wrap = document.querySelector(`[data-ai-msg-id="${CSS.escape(msgId)}"]`);
    const textEl = wrap && wrap.querySelector(".ai-msg-text");
    if (!textEl) return null;
    const rawText = textEl.textContent || "";
    const tokens = rawText.split(/(\s+)/);
    const wordSpans = [];
    const weights = [];
    let totalWeight = 0;

    textEl.innerHTML = tokens
      .map((tok) => {
        if (!tok || /^\s+$/.test(tok)) return escapeHtml(tok);
        const punctBonus = /[.!?…]$/.test(tok) ? 4.5 : /[,;:—-]$/.test(tok) ? 2.2 : 0;
        const w = Math.max(2, tok.length) + punctBonus;
        totalWeight += w;
        weights.push(totalWeight);
        return `<span class="ai-word">${escapeHtml(tok)}</span>`;
      })
      .join("");

    textEl.querySelectorAll(".ai-word").forEach((sp) => wordSpans.push(sp));
    textEl.classList.add("is-speaking");
    activeHighlightEl = textEl;
    return { textEl, wordSpans, weights, totalWeight };
  }

  function paintKaraokeProgress(karaoke, ratio) {
    if (!karaoke || !karaoke.wordSpans.length) return;
    const target = Math.max(0, Math.min(1, ratio)) * karaoke.totalWeight;
    let activeIdx = karaoke.weights.findIndex((w) => w >= target);
    if (activeIdx === -1) activeIdx = karaoke.wordSpans.length - 1;
    if (karaoke.lastIdx === activeIdx) return;
    karaoke.lastIdx = activeIdx;
    for (let i = 0; i < karaoke.wordSpans.length; i++) {
      const sp = karaoke.wordSpans[i];
      sp.classList.toggle("spoken", i <= activeIdx);
      sp.classList.toggle("active", i === activeIdx);
    }
  }

  function stopTts() {
    state.aiSpeaking = false;
    clearHighlight();
    if (currentTtsAudio) {
      currentTtsAudio.onended = null;
      currentTtsAudio.onerror = null;
      currentTtsAudio.onpause = null;
      currentTtsAudio.pause();
      currentTtsAudio.currentTime = 0;
      currentTtsAudio = null;
    }
    if (currentTtsUrl) {
      URL.revokeObjectURL(currentTtsUrl);
      currentTtsUrl = "";
    }
  }

  async function speakAiText(text, msgId = "") {
    const clean = String(text || "").trim();
    if (!clean) return false;
    stopTts();
    state.aiSpeaking = true;
    const karaoke = prepareKaraokeWords(msgId);
    try {
      const voiceSelect = $("ai-voice-select");
      const chosenVoice = (voiceSelect && voiceSelect.value) || (state.ai && state.ai.voice) || "ru-RU-SvetlanaNeural";
      const resp = await fetch("/api/ai/tts", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ text: clean, voice: chosenVoice }),
      });
      if (!resp.ok) {
        let errDetail = "";
        try {
          const j = await resp.json();
          errDetail = j.detail || "";
        } catch {}
        state.aiSpeaking = false;
        clearHighlight();
        showToast(errDetail ? `TTS: ${errDetail.slice(0, 90)}` : "Ошибка синтеза речи");
        return false;
      }
      const blob = await resp.blob();
      if (!state.aiSpeaking) return false;
      currentTtsUrl = URL.createObjectURL(blob);
      const audio = new Audio(currentTtsUrl);
      audio.preload = "auto";
      currentTtsAudio = audio;
      await new Promise((resolve) => {
        const tick = () => {
          if (currentTtsAudio !== audio) return;
          if (audio.duration && Number.isFinite(audio.duration) && audio.duration > 0) {
            paintKaraokeProgress(karaoke, audio.currentTime / audio.duration);
          }
          if (!audio.paused && !audio.ended) {
            currentTtsRaf = requestAnimationFrame(tick);
          }
        };
        const done = () => {
          state.aiSpeaking = false;
          clearHighlight();
          resolve();
        };
        audio.onplay = () => {
          currentTtsRaf = requestAnimationFrame(tick);
        };
        audio.onended = done;
        audio.onerror = done;
        audio.play().catch((err) => {
          console.warn("Audio play blocked:", err);
          done();
        });
      });
      return true;
    } catch (err) {
      console.warn("TTS fetch failed:", err);
      state.aiSpeaking = false;
      clearHighlight();
      return false;
    }
  }

  function maybeSpeakLatestAi(aiState) {
    if (!state.aiTtsEnabled) return;
    const msgs = (aiState && aiState.messages) || [];
    const last = msgs[msgs.length - 1];
    if (!last || last.role !== "assistant" || !last.text || last.id === state.aiLastSpokenId) return;
    if (last.text.startsWith("Ошибка:")) return;
    state.aiLastSpokenId = last.id;
    speakAiText(last.text, last.id);
  }

  function renderTtsToggle() {
    const btn = $("ai-tts-toggle");
    if (!btn) return;
    btn.textContent = state.aiTtsEnabled ? "💬 Диалог: ВКЛ" : "💬 Диалог: ВЫКЛ";
    btn.className = state.aiTtsEnabled ? "btn btn-mint" : "btn btn-soft";
  }
  renderTtsToggle();

  const voiceSelectEl = $("ai-voice-select");
  if (voiceSelectEl) {
    voiceSelectEl.addEventListener("change", async () => {
      const voice = voiceSelectEl.value;
      if (voice === "fish" && !(state.ai && state.ai.fish_configured)) {
        aiCfgBar.dataset.userToggled = "1";
        aiCfgBar.classList.remove("hidden");
        showToast("Вставь Fish Audio API Key и Voice ID (или ссылку на голос)");
      }
      const resp = await fetch("/api/ai/config", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ voice }),
      });
      if (resp.ok) {
        state.ai = await resp.json();
        const label = voiceSelectEl.options[voiceSelectEl.selectedIndex]?.text || voice;
        showToast(`Голос: ${label}`);
        if (state.aiTtsEnabled && (voice !== "fish" || state.ai.fish_configured)) {
          speakAiText("Привет! Вот так звучит мой голос.");
        }
      }
    });
  }

  const ttsToggleBtn = $("ai-tts-toggle");
  if (ttsToggleBtn) {
    ttsToggleBtn.addEventListener("click", () => {
      state.aiTtsEnabled = !state.aiTtsEnabled;
      localStorage.setItem("ecosync_ai_tts", state.aiTtsEnabled ? "1" : "0");
      if (!state.aiTtsEnabled) stopTts();
      renderTtsToggle();
      showToast(state.aiTtsEnabled ? "Режим диалога включён — ИИ отвечает голосом" : "Режим диалога выключен");
    });
  }

  const aiCfgBar = $("ai-config-bar");
  $("ai-key-toggle").addEventListener("click", () => {
    aiCfgBar.dataset.userToggled = "1";
    aiCfgBar.classList.toggle("hidden");
  });

  aiCfgBar.addEventListener("submit", async (e) => {
    e.preventDefault();
    const apiKey = $("ai-api-key-input").value.trim();
    const model = $("ai-model-input").value.trim() || "gemini-3.5-flash-lite";
    const fishKey = ($("ai-fish-key-input") && $("ai-fish-key-input").value.trim()) || "";
    const fishVoice = ($("ai-fish-voice-input") && $("ai-fish-voice-input").value.trim()) || "";
    if (!apiKey && !fishKey && !fishVoice && !(state.ai && state.ai.configured)) {
      showToast("Вставь Gemini или Fish Audio API-ключ");
      return;
    }
    const payload = { model };
    if (apiKey) payload.api_key = apiKey;
    if (fishKey) payload.fish_api_key = fishKey;
    if (fishVoice) payload.fish_voice_id = fishVoice;
    const resp = await fetch("/api/ai/config", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    if (resp.ok) {
      state.ai = await resp.json();
      $("ai-api-key-input").value = "";
      if ($("ai-fish-key-input")) $("ai-fish-key-input").value = "";
      aiCfgBar.dataset.userToggled = "1";
      aiCfgBar.classList.add("hidden");
      renderAi();
      showToast("Настройки ИИ и голоса сохранены");
    }
  });

  $("ai-clear-btn").addEventListener("click", async () => {
    const resp = await fetch("/api/ai/clear", { method: "POST", headers: authHeaders() });
    if (resp.ok) {
      state.ai = await resp.json();
      renderAi();
      showToast("Чат очищен");
    }
  });

  $("ai-messages").addEventListener("click", async (e) => {
    const speakBtn = e.target.closest("[data-ai-speak]");
    if (speakBtn) {
      const msg = ((state.ai && state.ai.messages) || []).find((m) => m.id === speakBtn.dataset.aiSpeak);
      if (msg && msg.text) {
        speakAiText(msg.text, msg.id);
      }
      return;
    }
    const btn = e.target.closest("[data-ai-copy]");
    if (!btn) return;
    const msg = ((state.ai && state.ai.messages) || []).find((m) => m.id === btn.dataset.aiCopy);
    if (!msg || !msg.text) return;
    try {
      await navigator.clipboard.writeText(msg.text);
      showToast("Сообщение скопировано");
    } catch {
      const ta = document.createElement("textarea");
      ta.value = msg.text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      showToast("Сообщение скопировано");
    }
  });

  async function sendAiPrompt(text) {
    const clean = String(text || "").trim();
    if (!clean || state.aiBusy) return;
    state.aiBusy = true;
    const sendBtn = $("ai-send-btn");
    sendBtn.disabled = true;
    state.ai = state.ai || { configured: true, model: "gemini-3.5-flash-lite", messages: [] };
    state.ai.messages = [
      ...(state.ai.messages || []),
      { id: "pending_" + Date.now(), role: "user", text: clean, source: "ПК", actions: [], timestamp: Date.now() / 1000 },
    ];
    renderAi();
    try {
      const resp = await fetch("/api/ai/chat", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ text: clean, source: "ПК" }),
      });
      const data = await resp.json();
      state.aiBusy = false;
      if (data.state) {
        state.ai = data.state;
        renderAi();
        maybeSpeakLatestAi(data.state);
      } else {
        renderAi();
      }
      if (!data.ok && data.reply) showToast(data.reply);
    } catch {
      state.aiBusy = false;
      renderAi();
      showToast("Ошибка запроса к Gemini");
    } finally {
      state.aiBusy = false;
      sendBtn.disabled = false;
    }
  }

  $("ai-chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("ai-chat-input");
    const txt = input.value.trim();
    if (!txt) return;
    input.value = "";
    await sendAiPrompt(txt);
  });

  document.querySelectorAll("[data-ai-prompt]").forEach((btn) => {
    btn.addEventListener("click", () => sendAiPrompt(btn.dataset.aiPrompt));
  });

  // Push-to-Talk Voice (Hold key V / М or press-and-hold button -> listens ONLY while held -> fast reply + voice!)
  let pttActive = false;
  let pttMode = ""; // "daemon" or "browser"
  let mediaRecorder = null;
  let audioChunks = [];
  const voiceBtn = $("ai-voice-btn");

  async function startPushToTalk() {
    if (pttActive || state.aiBusy) return;
    stopTts();
    pttActive = true;
    voiceBtn.classList.add("btn-recording");
    voiceBtn.textContent = "🔴 Слушаю...";
    const st = $("ai-status");
    if (st) st.textContent = "🔴 Слушаю... отпусти клавишу V (или кнопку), чтобы отправить";

    if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        if (!pttActive) {
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        pttMode = "browser";
        const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
          ? "audio/webm;codecs=opus"
          : MediaRecorder.isTypeSupported("audio/ogg;codecs=opus")
            ? "audio/ogg;codecs=opus"
            : "";
        audioChunks = [];
        mediaRecorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
        mediaRecorder.ondataavailable = (ev) => {
          if (ev.data && ev.data.size > 0) audioChunks.push(ev.data);
        };
        mediaRecorder.onstop = async () => {
          stream.getTracks().forEach((t) => t.stop());
          state.aiBusy = true;
          state.ai = state.ai || { configured: true, model: "gemini-3.5-flash-lite", messages: [] };
          state.ai.messages = [
            ...(state.ai.messages || []),
            { id: "pending_v_" + Date.now(), role: "user", text: "🎙️ Голосовая команда", source: "ПК", actions: [], timestamp: Date.now() / 1000 },
          ];
          renderAi();
          try {
            const blob = new Blob(audioChunks, { type: mediaRecorder.mimeType || "audio/webm" });
            const resp = await fetch("/api/ai/voice?source=" + encodeURIComponent("ПК"), {
              method: "POST",
              headers: authHeaders({ "Content-Type": blob.type || "audio/webm" }),
              body: blob,
            });
            const data = await resp.json();
            state.aiBusy = false;
            if (data.state) {
              state.ai = data.state;
              renderAi();
              maybeSpeakLatestAi(data.state);
            } else {
              renderAi();
            }
            if (!data.ok && data.reply) showToast(data.reply);
          } catch {
            state.aiBusy = false;
            renderAi();
            showToast("Ошибка отправки голоса");
          } finally {
            state.aiBusy = false;
            mediaRecorder = null;
          }
        };
        mediaRecorder.start();
        return;
      } catch {
        // Fall through to daemon mic
      }
    }

    // Native Linux Mint mic via daemon (works on http://192.168.x.x without browser mic permission!)
    try {
      const resp = await fetch("/api/ai/voice/start", { method: "POST", headers: authHeaders() });
      if (!resp.ok) {
        pttActive = false;
        voiceBtn.classList.remove("btn-recording");
        voiceBtn.textContent = "🎙️ Удерживай (V)";
        renderAi();
        showToast("Не удалось включить микрофон ПК");
        return;
      }
      pttMode = "daemon";
    } catch {
      pttActive = false;
      voiceBtn.classList.remove("btn-recording");
      voiceBtn.textContent = "🎙️ Удерживай (V)";
      renderAi();
      showToast("Ошибка запуска микрофона ПК");
    }
  }

  async function stopPushToTalk() {
    if (!pttActive) return;
    pttActive = false;
    voiceBtn.classList.remove("btn-recording");
    voiceBtn.textContent = "🎙️ Удерживай (V)";

    if (pttMode === "browser" && mediaRecorder && mediaRecorder.state === "recording") {
      pttMode = "";
      mediaRecorder.stop();
      return;
    }

    if (pttMode === "daemon") {
      pttMode = "";
      state.aiBusy = true;
      state.ai = state.ai || { configured: true, model: "gemini-3.5-flash-lite", messages: [] };
      state.ai.messages = [
        ...(state.ai.messages || []),
        { id: "pending_v_" + Date.now(), role: "user", text: "🎙️ Голосовая команда", source: "ПК", actions: [], timestamp: Date.now() / 1000 },
      ];
      renderAi();
      try {
        const resp = await fetch("/api/ai/voice/stop?source=" + encodeURIComponent("ПК"), {
          method: "POST",
          headers: authHeaders(),
        });
        const data = await resp.json();
        state.aiBusy = false;
        if (data.state) {
          state.ai = data.state;
          renderAi();
          maybeSpeakLatestAi(data.state);
        } else {
          renderAi();
        }
        if (!data.ok && data.reply) showToast(data.reply);
      } catch {
        state.aiBusy = false;
        renderAi();
        showToast("Ошибка отправки голоса");
      } finally {
        state.aiBusy = false;
      }
    }
  }

  voiceBtn.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    startPushToTalk();
  });
  window.addEventListener("pointerup", () => {
    if (pttActive) stopPushToTalk();
  });

  // Manual peer
  $("manual-peer-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const ip = $("peer-ip").value.trim();
    const port = Number($("peer-port").value || 8765);
    if (!ip) return;
    await fetch("/api/peers/manual", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ ip, http_port: port }),
    });
    $("peer-ip").value = "";
    showToast(`Добавлен ${ip}:${port}`);
  });

  $("refresh-btn").addEventListener("click", () => window.location.reload());

  // Render initial volume slider immediately
  renderVolume();
  connectWS();
})();
