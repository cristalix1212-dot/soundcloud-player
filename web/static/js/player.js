/* ─────────────── SoundCloud Player — front-end ───────────────
 *
 * Playback model: there is no separate "queue". Whatever list you are looking
 * at (search results, playlist, profile, history) becomes the playback
 * context, and "next"/"previous" walk through that list. Clicking a row starts
 * the context at that row, so ▶ / ⏭ always continue with the following track
 * instead of restarting.
 */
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
    ctx: { title: "", tracks: [], index: -1 },  // the list currently shown
    mode: "radio",                              // radio = algorithmic continuation
    radio: { seed: null, buffer: [], played: new Set(), loading: false, title: "" },
    played: [],                                 // real play history (for ⏮ in radio)
    current: null,
    shuffle: false,
    repeat: "off",       // off | all | one
    prefs: { volume: 0.85, quality: "high", theme: "dark" },
    hls: null,
    view: "home",
  };

  const audio = $("#audio");

  // Low-memory HLS configuration: small forward buffer, no back buffer, no
  // worker thread — playback stays smooth while RAM stays flat.
  const HLS_CFG = {
    enableWorker: false,
    lowLatencyMode: false,
    backBufferLength: 0,
    maxBufferLength: 20,
    maxMaxBufferLength: 30,
    maxBufferSize: 12 * 1000 * 1000,
    maxBufferHole: 0.5,
    capLevelToPlayerSize: true,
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
  const CHUNK = 120;

  function trackRow(t, opts = {}) {
    const playing = S.current && S.current.id === t.id;
    const pos = opts.number ?? "";
    return `
      <div class="row ${playing ? "playing" : ""}" data-track='${esc(JSON.stringify({
        id: t.id, title: t.title, artist: t.artist, duration: t.duration,
        artwork: t.artwork,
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
        <div class="acts" data-stop="1"><button class="play" data-act="play" title="Слушать">▶</button></div>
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
      <div class="entity" data-kind="${item.kind}" data-url="${esc(item.permalink_url || "")}" data-id="${item.id}">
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

  /**
   * Render a list and remember it as a playback context, so clicking any row
   * makes "next" continue through this very list.
   */
  function renderList(tracks, container, opts = {}) {
    if (!tracks.length) { container.innerHTML = `<div class="empty-state">Ничего не найдено</div>`; return; }
    let rendered = 0;
    container.innerHTML = "";
    const more = document.createElement("button");
    more.className = "btn btn-ghost btn-block";
    more.style.marginTop = "10px";
    more.textContent = "Показать ещё";
    const grow = () => {
      const slice = tracks.slice(rendered, rendered + CHUNK);
      more.insertAdjacentHTML("beforebegin", slice.map((t, i) =>
        trackRow(t, { ...opts, number: opts.numbered ? rendered + i + 1 : "" })).join(""));
      rendered += slice.length;
      bindRows(container, tracks, opts.title || "", opts.mode);
      more.classList.toggle("hidden", rendered >= tracks.length);
    };
    container.appendChild(more);
    more.addEventListener("click", grow);
    grow();
  }

  function bindRows(container, tracks, title, mode) {
    $$(".row", container).forEach((row) => {
      if (row.dataset.bound) return;
      row.dataset.bound = "1";
      row.addEventListener("click", (ev) => {
        const track = JSON.parse(row.dataset.track);
        if (ev.target.closest("[data-act]")) ev.stopPropagation();
        const idx = tracks.findIndex((x) => x.id === track.id);
        playContext(tracks, idx >= 0 ? idx : 0, title, { mode: mode === "list" ? "list" : undefined });
      });
    });
  }

  // ───────────────────────────── playback ─────────────────────────────
  function destroyHls() {
    if (S.hls) { try { S.hls.destroy(); } catch {} S.hls = null; }
  }

  function setPlayingUi(playing) {
    $("#playBtn").textContent = playing ? "❚❚" : "▶";
    document.body.classList.toggle("paused", !playing);
  }

  function updateNowPlaying(t) {
    $("#pbTitle").textContent = t ? t.title : "Ничего не играет";
    $("#pbArtist").textContent = t ? t.artist : "—";
    $("#pbCover").innerHTML = t && t.artwork ? `<img src="${esc(t.artwork)}" alt="">` : "♪";
    document.title = t ? `${t.title} — ${t.artist}` : "SoundCloud Player";
    $$(".row").forEach((r) => {
      const item = JSON.parse(r.dataset.track || "{}");
      const on = !!t && item.id === t.id;
      r.classList.toggle("playing", on);
      const num = r.querySelector(".num");
      if (num && (on || num.querySelector(".eq"))) {
        num.innerHTML = on ? `<span class="eq"><i></i><i></i><i></i></span>` : (num.dataset.pos || "");
      }
    });
    renderNowPlaying();
  }

  /**
   * Start playback.
   * opts.mode === "list" keeps the given order (playlists);
   * otherwise the engine switches to "radio": the next tracks are picked by
   * the recommendation service from the seed track, not from this list.
   */
  function playContext(tracks, index, title = "", opts = {}) {
    if (!tracks || !tracks.length) return;
    index = Math.max(0, Math.min(index, tracks.length - 1));
    S.ctx = { title: title || (tracks.length > 1 ? "Список" : "Трек"), tracks: tracks.slice(), index };
    const track = S.ctx.tracks[index];
    if (opts.mode === "list") {
      S.mode = "list";
    } else {
      S.mode = "radio";
      S.radio = { seed: track, buffer: [], played: new Set(), loading: false,
                  title: `Радио: ${track.artist || "похожие треки"}` };
      S.played = [];
    }
    updateModeUi();
    playTrack(track);
    if (S.mode === "radio") prefetchRadio();
  }

  function updateModeUi() {
    const on = S.mode === "radio";
    $("#radioBtn").classList.toggle("active", on);
    $("#radioBtn").title = on ? "Радио включено (подбор похожих)" : "Радио выключено (по порядку списка)";
  }

  function playTrack(track) {
    if (!track || !track.id) return;
    S.current = track;
    S.played.push(track);
    if (S.played.length > 50) S.played.shift();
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
    const start = () => audio.play().catch((e) => {
      setPlayingUi(false);
      toast("Не удалось воспроизвести: " + e.message, "err");
    });

    if (window.Hls && window.Hls.isSupported()) {
      const hls = new window.Hls(HLS_CFG);
      S.hls = hls;
      hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
        $("#playBtn").classList.remove("busy");
        $("#seekBar").disabled = false;
        start();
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
      audio.src = src;
      $("#playBtn").classList.remove("busy");
      $("#seekBar").disabled = false;
      start();
    }
    api("/api/recent", { method: "POST", body: { track } }).catch(() => {});
  }

  function togglePlay() {
    if (!S.current) {
      if (S.ctx.tracks.length) { next(true); }
      return;
    }
    if (audio.paused) audio.play().catch(() => {});
    else audio.pause();
  }

  function next(auto = false) {
    if (S.mode === "radio") { radioNext(auto); return; }
    const { tracks, index } = S.ctx;
    if (!tracks.length) return;
    let target;
    if (S.shuffle && tracks.length > 1) {
      do { target = Math.floor(Math.random() * tracks.length); } while (target === index);
    } else if (index + 1 < tracks.length) {
      target = index + 1;
    } else if (S.repeat === "all") {
      target = 0;
    } else {
      // The list ran out: keep the music going with similar tracks instead of
      // stopping silently — this is what "radio" is for.
      if (S.current) {
        toast("Список закончился — включаю похожие треки");
        startRadio(S.current);
        radioNext(true);
      }
      return;
    }
    S.ctx.index = target;
    playTrack(tracks[target]);
  }

  function previous() {
    if (S.mode === "radio" && S.played.length > 1) {
      S.played.pop();                       // drop the current
      const back = S.played[S.played.length - 1];
      S.played.pop();                       // it will be re-added on play
      if (back) { playTrack(back); return; }
    }
    const { tracks, index } = S.ctx;
    if (!tracks.length) return;
    let target = index - 1;
    if (target < 0) target = S.repeat === "all" ? tracks.length - 1 : 0;
    S.ctx.index = target;
    playTrack(tracks[target]);
  }

  // ───────────────────────────── radio (algorithmic) ─────────────────────────────
  function startRadio(seed) {
    S.mode = "radio";
    S.radio = {
      seed: seed || S.current,
      buffer: [],
      played: new Set(S.played.map((t) => t.id)),
      loading: false,
      title: `Радио: ${(seed && seed.artist) || "похожие треки"}`,
    };
    if (S.radio.seed) S.radio.played.add(S.radio.seed.id);
    updateModeUi();
    prefetchRadio();
  }

  async function prefetchRadio() {
    const r = S.radio;
    if (r.loading || r.buffer.length >= 4) return;
    const seed = r.seed || S.current;
    if (!seed || !seed.id) return;
    r.loading = true;
    try {
      const exclude = [...r.played].join(",");
      // extra seeds: the last few played tracks widen the similarity search
      const extra = S.played.slice(-3, -1).map((t) => t.id).filter(Boolean).join(",");
      const url = `/api/radio?seed=${seed.id}&exclude=${exclude}${extra ? "&extra=" + extra : ""}&limit=10`;
      const res = await api(url);
      const known = new Set([...r.played, ...r.buffer.map((t) => t.id)]);
      for (const t of res.tracks || []) {
        if (!known.has(t.id)) { r.buffer.push(t); known.add(t.id); }
      }
      renderNowPlaying();
    } catch (e) {
      toast("Не удалось подобрать похожие: " + e.message, "err");
    } finally {
      r.loading = false;
    }
  }

  async function radioNext(auto = false) {
    const r = S.radio;
    if (!r.buffer.length) {
      await prefetchRadio();
      if (!r.buffer.length) {
        if (!auto) toast("Похожих треков не нашлось");
        setPlayingUi(false);
        return;
      }
    }
    const track = r.buffer.shift();
    r.played.add(track.id);
    playTrack(track);
    if (r.buffer.length < 4) prefetchRadio();
  }

  function onEnded() {
    if (S.repeat === "one") { audio.currentTime = 0; audio.play().catch(() => {}); return; }
    next(true);
  }

  audio.addEventListener("play", () => setPlayingUi(true));
  audio.addEventListener("pause", () => setPlayingUi(false));
  audio.addEventListener("ended", onEnded);
  let seeking = false;
  audio.addEventListener("timeupdate", () => {
    if (!audio.duration || !isFinite(audio.duration)) return;
    if (!seeking) $("#seekBar").value = String(Math.round((audio.currentTime / audio.duration) * 1000));
    $("#curTime").textContent = fmt(audio.currentTime);
  });
  audio.addEventListener("loadedmetadata", () => {
    $("#durTime").textContent = fmt(audio.duration);
    $("#seekBar").disabled = false;
    $("#playBtn").classList.remove("busy");
  });

  $("#seekBar").addEventListener("input", () => { seeking = true; });
  $("#seekBar").addEventListener("change", () => {
    if (audio.duration) audio.currentTime = (Number($("#seekBar").value) / 1000) * audio.duration;
    seeking = false;
  });

  $("#playBtn").addEventListener("click", togglePlay);
  $("#nextBtn").addEventListener("click", () => next());
  $("#prevBtn").addEventListener("click", previous);

  $("#shuffleBtn").addEventListener("click", () => {
    S.shuffle = !S.shuffle;
    $("#shuffleBtn").classList.toggle("active", S.shuffle);
    api("/api/prefs", { method: "POST", body: { shuffle: S.shuffle } }).catch(() => {});
  });
  $("#repeatBtn").addEventListener("click", () => {
    S.repeat = S.repeat === "off" ? "all" : S.repeat === "all" ? "one" : "off";
    $("#repeatBtn").classList.toggle("active", S.repeat !== "off");
    $("#repeatBtn").textContent = S.repeat === "one" ? "↻1" : "↻";
    audio.loop = S.repeat === "one";
    api("/api/prefs", { method: "POST", body: { repeat: S.repeat } }).catch(() => {});
  });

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

  // ───────────────────── "now playing" list (replaces the queue) ─────────────────────
  function renderNowPlaying() {
    const list = $("#nowList");
    const radio = S.mode === "radio";
    const { tracks, index, title } = S.ctx;
    const badgeCount = radio ? S.radio.buffer.length : tracks.length;
    $("#nowBadge").textContent = badgeCount || "";
    $("#nowBadge").classList.toggle("hidden", !badgeCount);
    $("#nowTitle").textContent = radio ? (S.radio.title || "Радио") : (title || "Ничего не играет");
    $("#nowInfo").textContent = radio
      ? (S.radio.loading ? "подбираю…" : `похожих: ${S.radio.buffer.length}`)
      : (tracks.length ? `${index + 1} из ${tracks.length}` : "");
    $("#nowMode").textContent = radio ? "АЛГОРИТМ" : "СПИСОК";
    $("#nowMode").classList.toggle("radio", radio);

    if (radio) {
      const items = [S.current, ...S.radio.buffer].filter(Boolean);
      if (!items.length) { list.innerHTML = `<div class="empty-state">Включите трек — подберу похожие</div>`; return; }
      list.innerHTML = items.map((t, i) => `
        <div class="queue-item ${i === 0 ? "cur" : ""}" data-i="${i}">
          ${t.artwork ? `<img src="${esc(t.artwork)}" loading="lazy" alt="">` : `<div>♪</div>`}
          <div style="min-width:0">
            <div class="t">${esc(t.title)}</div>
            <div class="s">${esc(t.artist)} · ${fmt(t.duration)}</div>
          </div>
          <div class="q-actions">${i === 0 ? `<span class="q-status downloading">играет</span>`
                                          : `<span class="q-status">далее</span>`}</div>
        </div>`).join("");
      $$(".queue-item", list).forEach((node) => node.addEventListener("click", async () => {
        const i = Number(node.dataset.i);
        if (i === 0) return;
        const track = S.radio.buffer[i - 1];
        if (!track) return;
        S.radio.buffer = S.radio.buffer.slice(i);
        S.radio.played.add(track.id);
        playTrack(track);
      }));
      return;
    }

    if (!tracks.length) { list.innerHTML = `<div class="empty-state">Откройте плейлист или список</div>`; return; }
    const from = Math.max(0, Math.min(index - 30, tracks.length - 80));
    const slice = tracks.slice(Math.max(0, from), Math.max(0, from) + 90);
    list.innerHTML = slice.map((t, i) => {
      const realIdx = Math.max(0, from) + i;
      return `
        <div class="queue-item ${S.current && S.current.id === t.id ? "cur" : ""}" data-i="${realIdx}">
          ${t.artwork ? `<img src="${esc(t.artwork)}" loading="lazy" alt="">` : `<div>♪</div>`}
          <div style="min-width:0">
            <div class="t">${esc(t.title)}</div>
            <div class="s">${esc(t.artist)} · ${fmt(t.duration)}</div>
          </div>
          <div class="q-actions">${S.current && S.current.id === t.id ? `<span class="q-status downloading">играет</span>` : ""}</div>
        </div>`;
    }).join("");
    $$(".queue-item", list).forEach((node) => node.addEventListener("click", () => {
      const i = Number(node.dataset.i);
      S.ctx.index = i;
      playTrack(S.ctx.tracks[i]);
    }));
  }

  $("#nowToggle").addEventListener("click", () => $("#nowDrawer").classList.toggle("open"));
  $("#nowClose").addEventListener("click", () => $("#nowDrawer").classList.remove("open"));
  $("#nowShuffle").addEventListener("click", () => $("#shuffleBtn").click());

  $("#radioBtn").addEventListener("click", () => {
    if (S.mode === "radio") {
      S.mode = "list";
      const idx = S.ctx.tracks.findIndex((t) => S.current && t.id === S.current.id);
      if (idx >= 0) S.ctx.index = idx;
      toast("Режим: по порядку списка");
    } else {
      startRadio(S.current);
      toast("Режим: радио — подбор похожих треков");
    }
    updateModeUi();
    renderNowPlaying();
  });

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
        renderList(items, body, { title: `Поиск: ${q}` });
        $("#resultsActions").innerHTML = `<button class="btn btn-primary" id="playAllBtn">▶ Слушать все</button>`;
        $("#playAllBtn").addEventListener("click", () => playContext(items, 0, `Поиск: ${q}`));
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
      card.addEventListener("click", async (ev) => {
        const act = ev.target.closest("[data-act]")?.dataset.act;
        if (item.kind === "user") return resolveUrl(item.permalink_url);
        if (item.kind === "playlist") return resolveUrl(item.permalink_url);
        // track: play it inside the current results list so "next" continues
        const idx = items.findIndex((x) => x.id === item.id);
        if (act === "play" || !act) playContext(items, idx >= 0 ? idx : 0, "Результаты поиска");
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
    const tracks = pl.tracks || [];
    renderList(tracks, $("#plTracks"), { numbered: true, title: pl.title, mode: "list" });
    $("#plPlay").addEventListener("click", () => playContext(tracks, 0, pl.title, { mode: "list" }));
    $("#plShuffle").addEventListener("click", () => {
      S.shuffle = true;
      $("#shuffleBtn").classList.add("active");
      const start = Math.floor(Math.random() * tracks.length);
      playContext(tracks, start, pl.title, { mode: "list" });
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
    let tracks = user.tracks || [];
    renderList(tracks, $("#uTracks"), { numbered: true, title: user.username });
    $("#uPlay").addEventListener("click", () => playContext(tracks, 0, user.username));
    $("#uLikes").addEventListener("click", async () => {
      try {
        const r = await api(`/api/user/${user.id}?what=likes&limit=300`);
        tracks = r.item.tracks || [];
        renderList(tracks, $("#uTracks"), { numbered: true, title: `Лайки: ${user.username}` });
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
    $("#playOne").addEventListener("click", () => playContext([t], 0, "Трек"));
  }

  // ───────────────────────────── recents ─────────────────────────────
  async function loadRecent() {
    try {
      const r = await api("/api/recent");
      const items = r.items || [];
      const paint = (el, opts) => {
        if (!items.length) { el.className = "results-body empty-state"; el.textContent = "Пока пусто"; return; }
        el.className = "results-body";
        renderList(items, el, opts);
      };
      paint($("#recentList"), { title: "Недавние" });
      if (S.view === "recent") paint($("#recentBody"), { title: "Недавние" });
    } catch {}
  }
  $("#clearRecent").addEventListener("click", async () => {
    try {
      await api("/api/recent/clear", { method: "POST" });
      toast("История очищена", "ok");
      loadRecent();
    } catch (e) { toast(e.message, "err"); }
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
    if (S.current) playTrack(S.current);
  });
  $("#setTheme").addEventListener("change", (e) => applyTheme(e.target.value));
  $("#themeBtn").addEventListener("click", () => {
    const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(t);
    api("/api/prefs", { method: "POST", body: { theme: t } }).catch(() => {});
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
    if (on) { if (memTimer) { clearInterval(memTimer); memTimer = null; } }
    else if (!memTimer) { memTimer = setInterval(pollMemory, 12000); }
  }
  document.addEventListener("visibilitychange", () => setLowPower(document.hidden));

  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input, select, textarea")) return;
    if (e.code === "Space") { e.preventDefault(); togglePlay(); }
    if (e.code === "ArrowRight") next();
    if (e.code === "ArrowLeft") previous();
  });

  // Exposed for the native shell's global hotkeys (media keys, Ctrl+Alt+…).
  window.player = {
    next: () => next(),
    prev: () => previous(),
    toggle: () => togglePlay(),
    seek: (d) => { if (audio.duration) audio.currentTime = Math.max(0, Math.min(audio.duration, audio.currentTime + d)); },
  };

  // ───────────────────────────── boot ─────────────────────────────
  (async () => {
    try {
      const p = await api("/api/prefs");
      S.prefs = p.prefs;
      audio.volume = Number(S.prefs.volume ?? 0.85);
      $("#volumeBar").value = String(Math.round(audio.volume * 100));
      S.shuffle = !!S.prefs.shuffle;
      $("#shuffleBtn").classList.toggle("active", S.shuffle);
      S.repeat = S.prefs.repeat || "off";
      if (S.repeat !== "off") { $("#repeatBtn").classList.add("active"); }
      $("#repeatBtn").textContent = S.repeat === "one" ? "↻1" : "↻";
    } catch {}
    loadRecent();
    pollMemory();
    memTimer = setInterval(pollMemory, 12000);
    updateModeUi();
    renderNowPlaying();
    $("#searchInput").focus();
  })();
})();
