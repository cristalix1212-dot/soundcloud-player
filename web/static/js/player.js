/* ─────────────── SoundCloud Player — front-end ─────────────── */
(() => {
  "use strict";

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (sec) => {
    sec = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
             : `${m}:${String(s).padStart(2, "0")}`;
  };
  const fmtCount = (n) => n == null ? "" : n >= 1e6 ? (n / 1e6).toFixed(1).replace(".0", "") + "M"
                          : n >= 1e3 ? (n / 1e3).toFixed(1).replace(".0", "") + "K" : String(n);
  const isUrl = (s) => /^(https?:\/\/)?(www\.|m\.|on\.)?soundcloud\.com\//i.test((s || "").trim());

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...opts,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    let data;
    try { data = await res.json(); } catch { data = { ok: false, error: `HTTP ${res.status}` }; }
    if (!res.ok || data.ok === false) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function toast(msg, kind = "", ms = 3000) {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), ms);
  }

  // ───────────────────────────── state ─────────────────────────────
  const S = {
    queue: [],
    index: -1,
    current: null,
    shuffle: false,
    repeat: "off",
    prefs: { volume: 0.85, quality: "high", theme: "dark" },
    hls: null,
    rendered: 0,
    view: "home",
  };

  const audio = $("#audio");

  // Low-memory HLS configuration: small forward buffer, no back buffer at all,
  // no worker thread — playback still smooth, RAM stays flat.
  const HLS_CFG = {
    enableWorker: false,
    lowLatencyMode: false,
    backBufferLength: 0,
    maxBufferLength: 20,
    maxMaxBufferLength: 30,
    maxBufferSize: 12 * 1000 * 1000,
    maxBufferHole: 0.5,
    startLevel: -1,
    capLevelToPlayerSize: true,
    progressive: false,
  };

  // ───────────────────────────── helpers ─────────────────────────────
  function setView(name) {
    S.view = name;
    $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
    if (name === "recent") loadRecent();
    if (name === "settings") loadSettings();
  }
  $$(".nav-item").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));

  function applyTheme(t) {
    document.documentElement.dataset.theme = t;
    localStorage.setItem("scp-theme", t);
  }
  applyTheme(localStorage.getItem("scp-theme") || "dark");

  // hero equalizer (static when hidden to save CPU)
  (() => {
    const wrap = $("#heroWave");
    if (!wrap) return;
    for (let i = 0; i < 24; i++) {
      const b = document.createElement("i");
      b.style.height = `${18 + Math.abs(Math.sin(i * 0.7)) * 100}px`;
      b.style.animationDelay = `${(i % 9) * 0.11}s`;
      wrap.appendChild(b);
    }
  })();

  // ───────────────────────────── rendering ─────────────────────────────
  function trackRow(t, opts = {}) {
    const playing = S.current && S.current.id === t.id;
    const pos = opts.number ?? "";
    return `
      <div class="row ${playing ? "playing" : ""}" data-track='${esc(JSON.stringify({
        id: t.id, title: t.title, artist: t.artist, duration: t.duration,
        artwork: t.artwork, permalink_url: t.permalink_url,
      }))}'>
        <div class="num">${playing ? `<span class="eq"><i></i><i></i><i></i></span>` : pos}</div>
        ${t.artwork ? `<img class="art" src="${esc(t.artwork)}" loading="lazy" decoding="async" alt="">`
                    : `<div class="art"></div>`}
        <div class="meta">
          <div class="t">${esc(t.title)}</div>
          <div class="s">${esc(t.artist)}${t.genre ? " · " + esc(t.genre) : ""}${
            t.playback_count ? " · " + fmtCount(t.playback_count) + " прослушиваний" : ""}</div>
        </div>
        <div class="dur">${fmt(t.duration)}</div>
        <div class="acts" data-stop="1">
          <button class="play" data-act="play" title="Слушать">▶</button>
        </div>
      </div>`;
  }

  function entityCard(item) {
    const isPlaylist = item.kind === "playlist";
    const isUser = item.kind === "user";
    const title = isUser ? item.username : item.title;
    const cover = isUser ? item.avatar : item.artwork;
    const sub = isUser ? `${fmtCount(item.track_count)} треков`
      : isPlaylist ? `${fmtCount(item.track_count)} треков · ${esc(item.artist || "")}`
      : `${esc(item.artist)} · ${fmt(item.duration)}`;
    return `
      <div class="entity" data-kind="${item.kind}" data-url="${esc(item.permalink_url || "")}"
           data-id="${item.id}">
        <div class="cover">
          ${cover ? `<img src="${esc(cover)}" loading="lazy" decoding="async" alt="">`
                  : `<div class="grow">${isUser ? "◉" : isPlaylist ? "☰" : "♪"}</div>`}
          ${isPlaylist ? `<span class="pill pl">ПЛЕЙЛИСТ</span>` : ""}
          ${isUser ? `<span class="pill">ПРОФИЛЬ</span>` : ""}
          ${!isPlaylist && !isUser ? `<span class="pill">ТРЕК</span>` : ""}
          <div class="overlay" data-stop="1">
            <button class="btn btn-primary btn-sm" data-act="play">▶ Слушать</button>
          </div>
        </div>
        <div class="info">
          <div class="t" title="${esc(title)}">${esc(title)}</div>
          <div class="s">${sub}</div>
        </div>
      </div>`;
  }

  const CHUNK = 120;
  function renderTracks(tracks, container, opts = {}) {
    if (!tracks.length) { container.innerHTML = `<div class="empty-state">Ничего не найдено</div>`; return; }
    S.rendered = 0;
    container.innerHTML = "";
    const more = document.createElement("button");
    more.className = "btn btn-ghost btn-block";
    more.style.marginTop = "10px";
    more.textContent = "Показать ещё";
    const grow = () => {
      const slice = tracks.slice(S.rendered, S.rendered + CHUNK);
      const html = slice.map((t, i) => trackRow(t, { ...opts, number: opts.numbered ? S.rendered + i + 1 : "" })).join("");
      more.insertAdjacentHTML("beforebegin", html);
      S.rendered += slice.length;
      bindRows(container);
      more.classList.toggle("hidden", S.rendered >= tracks.length);
    };
    container.appendChild(more);
    more.addEventListener("click", grow);
    grow();
  }

  function bindRows(container) {
    $$(".row", container).forEach((row) => {
      if (row.dataset.bound) return;
      row.dataset.bound = "1";
      row.addEventListener("click", (ev) => {
        const track = JSON.parse(row.dataset.track);
        if (ev.target.closest("[data-act]")) ev.stopPropagation();
        if (!S.queue.some((x) => x.id === track.id)) {
          S.queue.push(track);
          renderQueue();
        }
        playTrack(track);
      });
    });
  }

  // ───────────────────────────── playback ─────────────────────────────
  function destroyHls() {
    if (S.hls) {
      try { S.hls.destroy(); } catch {}
      S.hls = null;
    }
  }

  function setPlayingUi(playing) {
    $("#playBtn").textContent = playing ? "❚❚" : "▶";
    document.body.classList.toggle("paused", !playing);
  }

  function updateNowPlaying(t) {
    $("#pbTitle").textContent = t ? t.title : "Ничего не играет";
    $("#pbArtist").textContent = t ? t.artist : "—";
    const cover = $("#pbCover");
    if (t && t.artwork) {
      cover.innerHTML = `<img src="${esc(t.artwork)}" alt="">`;
    } else {
      cover.innerHTML = "♪";
    }
    document.title = t ? `${t.title} — ${t.artist}` : "SoundCloud Player";
    $$(".row").forEach((r) => {
      const item = JSON.parse(r.dataset.track || "{}");
      r.classList.toggle("playing", !!t && item.id === t.id);
      const num = r.querySelector(".num");
      if (num) {
        if (t && item.id === t.id) num.innerHTML = `<span class="eq"><i></i><i></i><i></i></span>`;
        else if (!num.textContent.trim() || num.querySelector(".eq")) {
          const idx = S.queue.findIndex((x) => x.id === item.id);
          num.textContent = idx >= 0 ? idx + 1 : "";
        }
      }
    });
  }

  function playTrack(track, opts = {}) {
    if (!track || !track.id) return;
    S.current = track;
    updateNowPlaying(track);
    setPlayingUi(false);
    $("#playBtn").classList.add("busy");
    $("#seekBar").disabled = true;
    $("#curTime").textContent = "0:00";
    $("#durTime").textContent = fmt(track.duration);

    destroyHls();
    audio.pause();
    audio.removeAttribute("src");
    audio.load();

    const src = `/hls/${track.id}.m3u8`;
    const start = () => {
      audio.play().catch((e) => {
        setPlayingUi(false);
        toast("Не удалось воспроизвести: " + e.message, "err");
      });
    };

    if (window.Hls && window.Hls.isSupported()) {
      const hls = new window.Hls(HLS_CFG);
      S.hls = hls;
      hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
        $("#playBtn").classList.remove("busy");
        $("#seekBar").disabled = false;
        if (!opts.noAutoPlay) start();
      });
      hls.on(window.Hls.Events.ERROR, (_e, data) => {
        if (!data.fatal) return;
        $("#playBtn").classList.remove("busy");
        if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR) {
          try { hls.recoverMediaError(); return; } catch {}
        }
        toast("Ошибка потока: " + (data.details || data.type), "err");
        destroyHls();
      });
      hls.loadSource(src);
      hls.attachMedia(audio);
    } else {
      // Safari/iOS can play HLS natively
      audio.src = src;
      $("#playBtn").classList.remove("busy");
      $("#seekBar").disabled = false;
      if (!opts.noAutoPlay) start();
    }
    api("/api/recent", { method: "POST", body: { track } }).catch(() => {});
  }

  function togglePlay() {
    if (!S.current) {
      if (S.queue.length) { S.index = 0; playTrack(S.queue[0]); }
      return;
    }
    if (audio.paused) audio.play().catch(() => {});
    else audio.pause();
  }

  function step(delta) {
    if (!S.queue.length) return;
    let idx = S.index;
    if (idx < 0) idx = 0;
    if (S.shuffle && S.queue.length > 1) {
      let next = idx;
      while (next === idx) next = Math.floor(Math.random() * S.queue.length);
      S.index = next;
    } else {
      S.index = (idx + delta + S.queue.length) % S.queue.length;
    }
    playTrack(S.queue[S.index]);
  }

  function onEnded() {
    if (S.repeat === "one") { audio.currentTime = 0; audio.play().catch(() => {}); return; }
    const last = S.index >= S.queue.length - 1;
    if (last && S.repeat === "off" && !S.shuffle) { setPlayingUi(false); return; }
    step(1);
  }

  audio.addEventListener("play", () => setPlayingUi(true));
  audio.addEventListener("pause", () => setPlayingUi(false));
  audio.addEventListener("ended", onEnded);
  audio.addEventListener("timeupdate", () => {
    if (!audio.duration || !isFinite(audio.duration)) return;
    const frac = audio.currentTime / audio.duration;
    if (!seeking) $("#seekBar").value = String(Math.round(frac * 1000));
    $("#curTime").textContent = fmt(audio.currentTime);
    $("#durTime").textContent = fmt(audio.duration);
  });
  audio.addEventListener("loadedmetadata", () => {
    $("#durTime").textContent = fmt(audio.duration);
    $("#seekBar").disabled = false;
    $("#playBtn").classList.remove("busy");
  });

  let seeking = false;
  $("#seekBar").addEventListener("input", () => { seeking = true; });
  $("#seekBar").addEventListener("change", () => {
    if (audio.duration) audio.currentTime = (Number($("#seekBar").value) / 1000) * audio.duration;
    seeking = false;
  });

  $("#playBtn").addEventListener("click", togglePlay);
  $("#nextBtn").addEventListener("click", () => step(1));
  $("#prevBtn").addEventListener("click", () => {
    if (audio.currentTime > 4) { audio.currentTime = 0; return; }
    step(-1);
  });

  $("#shuffleBtn").addEventListener("click", () => {
    S.shuffle = !S.shuffle;
    $("#shuffleBtn").classList.toggle("active", S.shuffle);
  });
  $("#repeatBtn").addEventListener("click", () => {
    S.repeat = S.repeat === "off" ? "all" : S.repeat === "all" ? "one" : "off";
    $("#repeatBtn").classList.toggle("active", S.repeat !== "off");
    $("#repeatBtn").textContent = S.repeat === "one" ? "↻1" : "↻";
    audio.loop = S.repeat === "one";
  });

  // volume
  const vol = $("#volumeBar");
  vol.addEventListener("input", () => {
    const v = Number(vol.value) / 100;
    audio.volume = v;
    $("#muteBtn").textContent = v === 0 ? "🔇" : v < 0.5 ? "🔉" : "🔊";
    api("/api/prefs", { method: "POST", body: { volume: v } }).catch(() => {});
  });
  $("#muteBtn").addEventListener("click", () => {
    audio.muted = !audio.muted;
    $("#muteBtn").textContent = audio.muted ? "🔇" : "🔊";
  });

  // ───────────────────────────── queue ─────────────────────────────
  function renderQueue() {
    const list = $("#queueList");
    $("#queueBadge").textContent = S.queue.length;
    $("#queueBadge").classList.toggle("hidden", S.queue.length === 0);
    $("#queueInfo").textContent = S.queue.length ? `${S.queue.length} треков` : "";
    if (!S.queue.length) { list.innerHTML = `<div class="empty-state">Пусто</div>`; return; }
    list.innerHTML = S.queue.map((t, i) => `
      <div class="queue-item ${S.current && S.current.id === t.id ? "cur" : ""}" data-i="${i}">
        ${t.artwork ? `<img src="${esc(t.artwork)}" loading="lazy" alt="">` : `<div>♪</div>`}
        <div style="min-width:0">
          <div class="t">${esc(t.title)}</div>
          <div class="s">${esc(t.artist)} · ${fmt(t.duration)}</div>
        </div>
        <div class="q-actions"><button class="q-x" data-rm="${i}" title="Убрать">✕</button></div>
      </div>`).join("");
    $$(".queue-item", list).forEach((node) => node.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-rm]")) {
        const i = Number(ev.target.closest("[data-rm]").dataset.rm);
        S.queue.splice(i, 1);
        if (i < S.index) S.index--;
        renderQueue();
        return;
      }
      S.index = Number(node.dataset.i);
      playTrack(S.queue[S.index]);
    }));
  }
  $("#queueToggle").addEventListener("click", () => $("#queueDrawer").classList.toggle("open"));
  $("#queueClose").addEventListener("click", () => $("#queueDrawer").classList.remove("open"));
  $("#queueClear").addEventListener("click", () => { S.queue = []; S.index = -1; renderQueue(); });

  function playAll(tracks, fromIndex = 0) {
    if (!tracks.length) return;
    S.queue = tracks.slice();
    S.index = fromIndex;
    renderQueue();
    playTrack(S.queue[S.index]);
  }

  // ───────────────────────────── search / views ─────────────────────────────
  const KIND_LABELS = { all: "Везде", tracks: "Треки", playlists: "Плейлисты", users: "Профили" };

  async function runSearch(q, kind = "all") {
    q = (q || "").trim();
    if (!q) return;
    setView("search");
    $("#resultsHeader").classList.add("hidden");
    $("#resultsBody").innerHTML = `<div class="spinner"></div>`;
    if (isUrl(q)) return resolveUrl(q);
    try {
      const r = await api(`/api/search?q=${encodeURIComponent(q)}&kind=${kind}&limit=40`);
      const items = r.results || [];
      $("#resultsHeader").classList.remove("hidden");
      $("#crumb").textContent = "Поиск";
      $("#resultsTitle").textContent = `«${q}»`;
      $("#resultsSub").textContent = `${items.length} · ${KIND_LABELS[kind]}`;
      $("#resultsActions").innerHTML = "";
      const body = $("#resultsBody");
      if (!items.length) { body.innerHTML = `<div class="empty-state">Ничего не найдено</div>`; return; }
      if (kind === "tracks") {
        renderTracks(items, body);
        $("#resultsActions").innerHTML =
          `<button class="btn btn-primary" id="playAllBtn">▶ Слушать все</button>`;
        $("#playAllBtn").addEventListener("click", () => playAll(items));
        return;
      }
      body.innerHTML = `<div class="entity-grid">${items.map(entityCard).join("")}</div>`;
      bindEntities(items);
    } catch (e) {
      $("#resultsBody").innerHTML = `<div class="empty-state">Ошибка: ${esc(e.message)}</div>`;
    }
  }

  function bindEntities(items) {
    $$(".entity", $("#resultsBody")).forEach((card) => {
      const item = items.find((x) => String(x.id) === card.dataset.id && x.kind === card.dataset.kind);
      if (!item) return;
      card.addEventListener("click", (ev) => {
        const act = ev.target.closest("[data-act]")?.dataset.act;
        if (act === "play" && item.kind === "track") {
          const t = { id: item.id, title: item.title, artist: item.artist,
                      duration: item.duration, artwork: item.artwork };
          if (!S.queue.some((x) => x.id === t.id)) { S.queue.push(t); renderQueue(); }
          playTrack(t);
          return;
        }
        if (item.kind === "user") return openUser(item.permalink_url);
        if (item.kind === "playlist") return openPlaylist(item.permalink_url);
        if (item.kind === "track") {
          const t = { id: item.id, title: item.title, artist: item.artist,
                      duration: item.duration, artwork: item.artwork };
          if (!S.queue.some((x) => x.id === t.id)) { S.queue.push(t); renderQueue(); }
          playTrack(t);
        }
      });
    });
  }

  async function resolveUrl(url) {
    setView("search");
    $("#resultsBody").innerHTML = `<div class="spinner"></div>`;
    try {
      const r = await api(`/api/resolve?url=${encodeURIComponent(url)}`);
      const item = r.item;
      if (item.kind === "playlist") return showPlaylist(item);
      if (item.kind === "user") return showUser(item);
      return showTrack(item);
    } catch (e) {
      $("#resultsHeader").classList.remove("hidden");
      $("#crumb").textContent = "Ссылка";
      $("#resultsTitle").textContent = "Не удалось открыть";
      $("#resultsSub").textContent = "";
      $("#resultsActions").innerHTML = "";
      $("#resultsBody").innerHTML = `<div class="empty-state">${esc(e.message)}</div>`;
    }
  }

  async function openPlaylist(url) {
    setView("search");
    $("#resultsBody").innerHTML = `<div class="spinner"></div>`;
    try {
      const r = await api(`/api/resolve?url=${encodeURIComponent(url)}`);
      showPlaylist(r.item);
    } catch (e) {
      $("#resultsBody").innerHTML = `<div class="empty-state">${esc(e.message)}</div>`;
    }
  }

  function showPlaylist(pl) {
    $("#resultsHeader").classList.add("hidden");
    const total = (pl.tracks || []).reduce((a, t) => a + (t.duration || 0), 0);
    $("#resultsBody").innerHTML = `
      <div class="pl-head">
        ${pl.artwork ? `<img src="${esc(pl.artwork)}" alt="">` : `<div>☰</div>`}
        <div>
          <div class="kicker">Плейлист · ${fmtCount(pl.track_count)} треков · ${fmt(total)}</div>
          <h1>${esc(pl.title)}</h1>
          <div class="by">${esc(pl.artist || "")}</div>
          <div class="acts">
            <button class="btn btn-primary" id="plPlay">▶ Слушать всё</button>
            <button class="btn btn-ghost" id="plShuffle">⤨ Перемешать</button>
          </div>
        </div>
      </div>
      <div class="results-body" id="plTracks"></div>`;
    renderTracks(pl.tracks || [], $("#plTracks"), { numbered: true });
    $("#plPlay").addEventListener("click", () => playAll(pl.tracks || []));
    $("#plShuffle").addEventListener("click", () => {
      const arr = (pl.tracks || []).slice().sort(() => Math.random() - 0.5);
      playAll(arr);
    });
  }

  function showUser(user) {
    $("#resultsHeader").classList.add("hidden");
    $("#resultsBody").innerHTML = `
      <div class="pl-head">
        ${user.avatar ? `<img src="${esc(user.avatar)}" alt="">` : `<div>◉</div>`}
        <div>
          <div class="kicker">Профиль · ${fmtCount(user.track_count)} треков</div>
          <h1>${esc(user.username)}</h1>
          <div class="by">${esc(user.full_name || "")}</div>
          <div class="acts">
            <button class="btn btn-primary" id="uPlay">▶ Слушать всё</button>
            <button class="btn btn-ghost" id="uLikes">❤ Лайки</button>
          </div>
        </div>
      </div>
      <div class="results-body" id="uTracks"></div>`;
    renderTracks(user.tracks || [], $("#uTracks"), { numbered: true });
    $("#uPlay").addEventListener("click", () => playAll(user.tracks || []));
    $("#uLikes").addEventListener("click", async () => {
      try {
        const r = await api(`/api/user/${user.id}?what=likes&limit=300`);
        renderTracks(r.item.tracks || [], $("#uTracks"), { numbered: true });
      } catch (e) { toast(e.message, "err"); }
    });
  }

  function showTrack(t) {
    $("#resultsHeader").classList.remove("hidden");
    $("#crumb").textContent = "Трек";
    $("#resultsTitle").textContent = t.title;
    $("#resultsSub").textContent = `${t.artist} · ${fmt(t.duration)}`;
    $("#resultsActions").innerHTML = `<button class="btn btn-primary" id="playOne">▶ Слушать</button>`;
    $("#resultsBody").innerHTML = `
      <div class="pl-head">
        ${t.artwork ? `<img src="${esc(t.artwork)}" alt="">` : `<div>♪</div>`}
        <div>
          <div class="kicker">Трек · ${fmt(t.duration)}</div>
          <h1>${esc(t.title)}</h1>
          <div class="by">${esc(t.artist)}</div>
        </div>
      </div>`;
    $("#playOne").addEventListener("click", () => {
      const tr = { id: t.id, title: t.title, artist: t.artist, duration: t.duration, artwork: t.artwork };
      if (!S.queue.some((x) => x.id === tr.id)) { S.queue.push(tr); renderQueue(); }
      playTrack(tr);
    });
  }

  async function openUser(url) { await resolveUrl(url); }

  // ───────────────────────────── recents ─────────────────────────────
  async function loadRecent() {
    try {
      const r = await api("/api/recent");
      const items = r.items || [];
      const render = (container) => {
        if (!items.length) { container.className = "results-body empty-state"; container.textContent = "Пока пусто"; return; }
        container.className = "results-body";
        renderTracks(items, container, { numbered: false });
      };
      render($("#recentList"));
      if (S.view === "recent") render($("#recentBody"));
    } catch {}
  }
  $("#clearRecent").addEventListener("click", async () => {
    try {
      await api("/api/recent", { method: "POST", body: { track: {} } }).catch(() => {});
      // nothing to clear server-side apart from rewriting an empty file
      await fetch("/api/recent").catch(() => {});
      toast("История хранится локально в data/recent.json");
    } catch {}
  });

  // ───────────────────────────── settings ─────────────────────────────
  async function loadSettings() {
    try {
      const [prefs, mem] = await Promise.all([api("/api/prefs"), api("/api/memory").catch(() => ({}))]);
      S.prefs = prefs.prefs;
      $("#setQuality").value = S.prefs.quality;
      $("#setTheme").value = document.documentElement.dataset.theme;
      $("#memRows").innerHTML = `
        <div><span>Сервер</span><b>${mem.server_mb ?? "—"} МБ</b></div>
        <div><span>PID</span><b>${mem.pid ?? "—"}</b></div>
        <div><span>Качество</span><b>${S.prefs.quality === "low" ? "AAC 96" : "AAC 160"}</b></div>
        <div><span>Буфер</span><b>≤ 30 с</b></div>`;
    } catch (e) { toast(e.message, "err"); }
  }
  $("#setQuality").addEventListener("change", async (e) => {
    S.prefs = (await api("/api/prefs", { method: "POST", body: { quality: e.target.value } })).prefs;
    toast("Качество: " + (e.target.value === "low" ? "AAC 96" : "AAC 160"), "ok");
    if (S.current) playTrack(S.current, { noAutoPlay: false });
  });
  $("#setTheme").addEventListener("change", (e) => applyTheme(e.target.value));
  $("#themeBtn").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(next);
    api("/api/prefs", { method: "POST", body: { theme: next } }).catch(() => {});
  });

  // ───────────────────────────── forms ─────────────────────────────
  $("#searchForm").addEventListener("submit", (e) => {
    e.preventDefault();
    runSearch($("#searchInput").value, $("#searchKind").value);
  });
  $("#quickBtn").addEventListener("click", () => {
    const v = $("#quickUrl").value.trim();
    if (!v) return toast("Вставьте ссылку SoundCloud", "err");
    setView("search");
    resolveUrl(v);
  });
  $("#quickUrl").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); $("#quickBtn").click(); }
  });

  // ───────────────────────────── memory / low power ─────────────────────────────
  let memTimer = null;
  async function pollMemory() {
    if (document.hidden) return;
    try {
      const m = await api("/api/memory");
      $("#memChip").textContent = `${m.server_mb ?? "—"} МБ`;
    } catch {}
  }
  function setLowPower(on) {
    document.body.classList.toggle("lowpower", on);
    if (on) {
      if (memTimer) { clearInterval(memTimer); memTimer = null; }
    } else if (!memTimer) {
      memTimer = setInterval(pollMemory, 12000);
    }
  }
  document.addEventListener("visibilitychange", () => setLowPower(document.hidden));
  window.addEventListener("blur", () => setLowPower(true));
  window.addEventListener("focus", () => setLowPower(false));

  // global shortcuts
  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input, select, textarea")) return;
    if (e.code === "Space") { e.preventDefault(); togglePlay(); }
    if (e.code === "ArrowRight") step(1);
    if (e.code === "ArrowLeft") step(-1);
  });

  // ───────────────────────────── boot ─────────────────────────────
  (async () => {
    try {
      const p = await api("/api/prefs");
      S.prefs = p.prefs;
      audio.volume = Number(S.prefs.volume ?? 0.85);
      $("#volumeBar").value = String(Math.round(audio.volume * 100));
    } catch {}
    loadRecent();
    pollMemory();
    memTimer = setInterval(pollMemory, 12000);
    $("#searchInput").focus();
  })();
})();
