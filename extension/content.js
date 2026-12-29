(() => {
  const ENDPOINT = "http://127.0.0.1:8765/api/media/browser_state";
  let lastSentKey = "";

  function detectSource(host) {
    if (host.includes("music.yandex")) return "Яндекс Музыка";
    if (host.includes("music.youtube")) return "YouTube Music";
    if (host.includes("youtube.com")) return "YouTube";
    if (host.includes("vk")) return "VK";
    return "Браузер";
  }

  function getMediaSessionInfo() {
    try {
      const meta = navigator.mediaSession && navigator.mediaSession.metadata;
      if (meta && meta.title) {
        return {
          title: String(meta.title || "").trim(),
          artist: String(meta.artist || "").trim(),
        };
      }
    } catch {}
    return { title: "", artist: "" };
  }

  function findYandexMusicTrackUrl(metaTitle, metaArtist) {
    // 1. Search inside the bottom player bar first (supports both old and new music.yandex.ru UI)
    const barSelectors = [
      "footer",
      '[class*="PlayerBar"]',
      '[class*="player-controls"]',
      '[class*="bar__content"]',
      '[data-test-id*="player"]',
      '[data-test-id*="PLAYER"]',
    ];
    for (const sel of barSelectors) {
      const bar = document.querySelector(sel);
      if (!bar) continue;
      const trackLink =
        bar.querySelector('a[href*="/album/"][href*="/track/"]') ||
        bar.querySelector('a[href*="/track/"]');
      if (trackLink && trackLink.href) {
        return trackLink.href;
      }
    }

    // 2. Match any track link on the page whose text equals the active MediaSession title
    if (metaTitle) {
      const lowTitle = metaTitle.toLowerCase();
      const allTrackLinks = document.querySelectorAll('a[href*="/track/"]');
      for (const a of allTrackLinks) {
        if ((a.textContent || "").trim().toLowerCase() === lowTitle && a.href) {
          return a.href;
        }
      }
    }

    // 3. Fallback: if current URL is already a specific album/track/playlist, use it
    const href = window.location.href;
    if (href.includes("/track/") || href.includes("/album/")) {
      return href;
    }

    // 4. Universal fallback for "Моя волна" / home page: direct search link with artist + title
    const query = [metaArtist, metaTitle].filter(Boolean).join(" ").trim();
    if (query) {
      return `https://music.yandex.ru/search?text=${encodeURIComponent(query)}`;
    }
    return href;
  }

  function findYouTubeMusicUrl(posSec, metaTitle, metaArtist) {
    const href = window.location.href;
    try {
      const u = new URL(href);
      if (u.pathname === "/watch" && u.searchParams.has("v")) {
        if (posSec > 0) u.searchParams.set("t", `${posSec}s`);
        return u.toString();
      }
    } catch {}

    const playerLink = document.querySelector('ytmusic-player-bar a[href*="watch?v="], a.ytp-title-link[href*="watch?v="]');
    if (playerLink && playerLink.href) {
      try {
        const u = new URL(playerLink.href);
        if (posSec > 0) u.searchParams.set("t", `${posSec}s`);
        return u.toString();
      } catch {
        return playerLink.href;
      }
    }

    const query = [metaArtist, metaTitle].filter(Boolean).join(" ").trim();
    if (query) {
      return `https://music.youtube.com/search?q=${encodeURIComponent(query)}`;
    }
    return href;
  }

  function buildHandoffUrl(source, posSec, metaTitle, metaArtist) {
    const href = window.location.href;
    if (source === "Яндекс Музыка") {
      return findYandexMusicTrackUrl(metaTitle, metaArtist);
    }
    if (source === "YouTube Music") {
      return findYouTubeMusicUrl(posSec, metaTitle, metaArtist);
    }
    if (source === "YouTube") {
      try {
        const u = new URL(href);
        if (u.pathname === "/watch" && u.searchParams.has("v")) {
          if (posSec > 0) u.searchParams.set("t", `${posSec}s`);
          return u.toString();
        }
      } catch {}
      return href;
    }
    return href;
  }

  function readState() {
    const host = window.location.hostname;
    const source = detectSource(host);
    const media = document.querySelector("video, audio");
    const posSec = media && Number.isFinite(media.currentTime) ? Math.floor(media.currentTime) : 0;
    const durationSec = media && Number.isFinite(media.duration) ? Math.floor(media.duration) : 0;
    const playing = Boolean(
      (media && !media.paused && !media.ended) ||
        (navigator.mediaSession && navigator.mediaSession.playbackState === "playing")
    );

    const ms = getMediaSessionInfo();
    const docTitle = document.title
      .replace(/^\(\d+\)\s*/, "")
      .replace(/\s*-\s*YouTube$/, "")
      .trim();

    const title = ms.title ? (ms.artist ? `${ms.artist} — ${ms.title}` : ms.title) : (docTitle || source);

    return {
      source,
      title,
      url: window.location.href,
      handoff_url: buildHandoffUrl(source, posSec, ms.title, ms.artist),
      position_sec: posSec,
      duration_sec: durationSec,
      playing,
    };
  }

  function pushState(force = false) {
    const st = readState();
    // Skip YouTube home feed when nothing is playing
    if (st.source === "YouTube" && !st.url.includes("/watch") && !st.url.includes("/shorts/")) {
      return;
    }
    // For music tabs, allow background tabs too when playing!
    if (document.hidden && !st.playing && !force) return;

    const key = `${st.handoff_url}|${st.playing}|${Math.floor(st.position_sec / 2)}`;
    if (!force && key === lastSentKey) return;
    lastSentKey = key;

    fetch(ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(st),
    }).catch(() => {});
  }

  setInterval(() => pushState(false), 2000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pushState(true);
  });
  window.addEventListener("pause", () => pushState(true), true);
  window.addEventListener("play", () => pushState(true), true);
})();
