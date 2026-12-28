/* Folio public gallery: masonry feed, filters, viewer, 18+ gate, image protection. */
(() => {
  "use strict";
  const boot = JSON.parse(document.getElementById("boot").textContent);
  const S = boot.settings;
  const isShare = boot.mode === "share";
  const $ = (sel) => document.querySelector(sel);

  const state = {
    items: [], more: true, loading: false, filter: cleanFilter(boot.filter || {}),
    ageOk: !!boot.ageOk, cols: 0, colEls: [], colH: [],
    list: null, idx: -1, pushed: false, filters: null, openTab: null,
  };

  const grid = $("#grid");
  const viewer = $("#viewer");
  const vImg = $("#v-img");

  // ---------------------------------------------------------- utilities
  function el(tag, attrs = {}, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") e.className = v;
      else if (k === "html") e.innerHTML = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k);
    return e;
  }
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function formatCaption(text) {
    let h = esc(text);
    h = h.replace(/(https?:\/\/[^\s<]+[^\s<.,;:!?)])/g, '<a href="$1" target="_blank" rel="noopener">$1</a>');
    h = h.replace(/(^|[\s(])@([A-Za-z0-9_](?:[A-Za-z0-9._]{0,28}[A-Za-z0-9_])?)/g,
      (m, pre, u) => `${pre}<a href="https://instagram.com/${u}" target="_blank" rel="noopener">@${u}</a>`);
    return h;
  }
  function formatDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return isNaN(d) ? "" : d.toLocaleDateString(undefined, { year: "numeric", month: "long" });
  }
  function cleanFilter(f) {
    const out = {};
    for (const k of ["album", "model", "tag"]) if (f[k]) { out[k] = f[k]; out[k + "_label"] = f[k + "_label"] || f[k]; }
    return out;
  }
  const locked = (it) => it.nsfw && !state.ageOk;
  const sfwFirst = !boot.ageOk;
  const filterPath = () => {
    for (const k of ["album", "model", "tag"]) if (state.filter[k]) return `/${k}/${state.filter[k]}`;
    return "/";
  };

  // ---------------------------------------------------------- protection
  if (S.protect_images === "1" && !isShare) {
    document.body.classList.add("protect");
    document.addEventListener("contextmenu", (e) => {
      if (e.target.closest(".tile, .viewer-stage, img")) e.preventDefault();
    });
    document.addEventListener("dragstart", (e) => { if (e.target.closest(".tile, img")) e.preventDefault(); });
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && ["s", "p"].includes(e.key.toLowerCase())) e.preventDefault();
    });
  }

  // ---------------------------------------------------------- masonry
  function colCount() {
    const w = grid.clientWidth || window.innerWidth;
    return w >= 1500 ? 5 : w >= 1050 ? 4 : w >= 700 ? 3 : 2;
  }
  function layout(force) {
    const n = colCount();
    if (!force && n === state.cols) return;
    state.cols = n;
    grid.replaceChildren();
    state.colEls = []; state.colH = new Array(n).fill(0);
    for (let i = 0; i < n; i++) { const c = el("div", { class: "col" }); grid.append(c); state.colEls.push(c); }
    state.items.forEach((it, i) => place(it, i));
  }
  function place(it, i) {
    let c = 0;
    for (let k = 1; k < state.cols; k++) if (state.colH[k] < state.colH[c] - 0.01) c = k;
    state.colEls[c].append(tile(it, i));
    state.colH[c] += it.w && it.h ? it.h / it.w : 1;
  }
  function tile(it, i) {
    const lock = locked(it);
    const a = el("a", {
      class: "tile" + (lock ? " locked" : ""), href: isShare ? "#" : `/p/${it.id}`, "data-i": i,
      "aria-label": it.title || (lock ? "18+ photo" : "Photo"),
    });
    a.style.aspectRatio = `${it.w || 1} / ${it.h || 1}`;
    const img = el("img", { alt: it.title || "", loading: "lazy", decoding: "async", draggable: "false" });
    img.addEventListener("load", () => a.classList.add("loaded"));
    img.src = lock ? it.blur : it.thumb;
    a.append(img);
    if (it.nsfw) a.append(el("span", { class: "badge" }, "18+"));
    if (it.private && !isShare) a.append(el("span", { class: "badge priv", title: "Private: only visible with the password" }, "🔒"));
    if (lock) a.append(el("span", { class: "reveal" }, "Tap to view"));
    a.append(el("span", { class: "shield" }));
    a.addEventListener("click", (e) => { e.preventDefault(); openAt(state.items, i, true); });
    return a;
  }

  // ---------------------------------------------------------- feed loading
  let feedToken = 0;
  async function loadMore() {
    if (state.loading || !state.more) return;
    state.loading = true;
    const token = feedToken;
    $("#spinner").hidden = false;
    try {
      let url;
      if (isShare) url = `/api/share/${encodeURIComponent(boot.token)}`;
      else {
        const p = new URLSearchParams({ offset: state.items.length, limit: 30 });
        // Until the visitor confirms their age, 18+ photos (shown blurred) go below the rest.
        // Decided once per page load, so paging stays consistent if they confirm halfway down.
        if (sfwFirst) p.set("sfw_first", "1");
        for (const k of ["album", "model", "tag"]) if (state.filter[k]) p.set(k, state.filter[k]);
        url = `/api/feed?${p}`;
      }
      const r = await fetch(url, { credentials: "same-origin" });
      if (!r.ok) throw new Error(r.status);
      const data = await r.json();
      if (token !== feedToken) return; // filter changed while loading
      const start = state.items.length;
      state.items.push(...data.items);
      state.more = data.more;
      if (!state.cols) layout(true);
      else data.items.forEach((it, k) => place(it, start + k));
      $("#empty").hidden = state.items.length > 0;
      updateAgeToggle();
      adoptFeed();
      if (!viewer.hidden && state.list === state.items) updateNav();
    } catch (e) {
      console.error("Feed failed", e);
      state.more = false;
    } finally {
      if (token === feedToken) state.loading = false;
      $("#spinner").hidden = true;
      // keep filling if the sentinel is still on screen
      if (state.more) requestAnimationFrame(checkSentinel);
    }
  }
  function resetFeed() {
    feedToken++;
    state.items = []; state.more = true; state.loading = false; state.cols = 0;
    grid.replaceChildren();
    $("#empty").hidden = true;
    loadMore();
  }
  const sentinel = $("#sentinel");
  function checkSentinel() {
    const r = sentinel.getBoundingClientRect();
    if (r.top < window.innerHeight + 1400) loadMore();
  }
  new IntersectionObserver((ents) => { if (ents.some((e) => e.isIntersecting)) loadMore(); },
    { rootMargin: "1400px 0px" }).observe(sentinel);

  let resizeT;
  window.addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => layout(false), 120); });

  // ---------------------------------------------------------- filters
  async function loadFilters() {
    if (isShare) return;
    try {
      state.filters = await (await fetch("/api/filters")).json();
    } catch { state.filters = { albums: [], models: [], tags: [] }; }
    // open the tab that matches the current filter
    for (const k of ["album", "model", "tag"]) if (state.filter[k]) state.openTab = k;
    renderFilters();
    renderFilterHead();
  }
  const TAB_DEFS = [["album", "albums", "Albums"], ["model", "models", "Models"], ["tag", "tags", "Tags"]];
  function renderFilters() {
    const tabs = $("#tabs"), chips = $("#chips");
    if (!tabs) return;
    tabs.replaceChildren();
    const any = TAB_DEFS.some(([, key]) => state.filters[key].length);
    const active = Object.keys(state.filter).find((k) => !k.endsWith("_label"));
    if (any) {
      tabs.append(el("button", {
        class: "tab", role: "tab", "aria-selected": String(!active && !state.openTab),
        onclick: () => { state.openTab = null; setFilter(null); },
      }, "All"));
      for (const [kind, key, label] of TAB_DEFS) {
        if (!state.filters[key].length) continue;
        tabs.append(el("button", {
          class: "tab", role: "tab", "aria-selected": String(state.openTab === kind),
          onclick: () => { state.openTab = state.openTab === kind ? null : kind; renderFilters(); },
        }, label));
      }
    }
    const ageBtn = el("button", { class: "tab age-toggle", id: "age-toggle", hidden: true, onclick: () => askAge() }, "Show 18+");
    tabs.append(ageBtn);
    updateAgeToggle();

    chips.replaceChildren();
    if (state.openTab) {
      const key = TAB_DEFS.find((d) => d[0] === state.openTab)[1];
      for (const f of state.filters[key]) {
        const on = state.filter[state.openTab] === f.slug;
        chips.append(el("a", {
          class: "chip" + (on ? " on" : ""), href: `/${state.openTab}/${f.slug}`,
          onclick: (e) => { e.preventDefault(); setFilter(on ? null : { [state.openTab]: f.slug, [state.openTab + "_label"]: f.name }); },
        }, f.name, el("small", {}, String(f.n))));
      }
    }
  }
  function updateAgeToggle() {
    const b = $("#age-toggle");
    if (b) b.hidden = state.ageOk || !state.items.some((i) => i.nsfw);
  }
  function renderFilterHead() {
    const head = $("#filter-head");
    if (!head) return;
    const kind = ["album", "model", "tag"].find((k) => state.filter[k]);
    if (!kind) { head.hidden = true; return; }
    const label = state.filter[kind + "_label"];
    const kids = [el("div", { class: "kind" }, kind === "tag" ? "Tagged" : kind), el("h1", {}, kind === "tag" ? `#${label}` : label)];
    if (kind === "album" && state.filters) {
      const a = state.filters.albums.find((x) => x.slug === state.filter.album);
      if (a && a.description) kids.push(el("p", { class: "desc" }, a.description));
    }
    const links = el("div", { class: "links" });
    if (kind === "model" && state.filters) {
      const m = state.filters.models.find((x) => x.slug === state.filter.model);
      if (m && m.url) links.append(el("a", { href: m.url, target: "_blank", rel: "noopener" }, `${m.name}'s portfolio ↗`));
    }
    links.append(el("a", { href: "/", onclick: (e) => { e.preventDefault(); state.openTab = null; setFilter(null); } }, "← All photos"));
    kids.push(links);
    head.replaceChildren(...kids);
    head.hidden = false;
  }
  function setFilter(f, push = true) {
    state.filter = cleanFilter(f || {});
    if (push) history.pushState({}, "", filterPath());
    renderFilters();
    renderFilterHead();
    const kind = ["album", "model", "tag"].find((k) => state.filter[k]);
    document.title = kind ? `${state.filter[kind + "_label"]} · ${S.site_name}` : S.site_name;
    resetFeed();
    const nav = $("#filters");
    if (nav && window.scrollY > nav.offsetTop) window.scrollTo({ top: nav.offsetTop, behavior: "smooth" });
  }
  const filtersNav = $("#filters");
  if (filtersNav) {
    window.addEventListener("scroll", () => {
      filtersNav.classList.toggle("stuck", filtersNav.getBoundingClientRect().top <= 0 && window.scrollY > 10);
    }, { passive: true });
  }

  // ---------------------------------------------------------- age gate
  function askAge(then) {
    const modal = $("#age-modal");
    $("#age-text").textContent = S.age_gate_text;
    modal.hidden = false;
    $("#age-yes").focus();
    $("#age-yes").onclick = async () => {
      try { await fetch("/api/age", { method: "POST", credentials: "same-origin" }); } catch {}
      state.ageOk = true;
      modal.hidden = true;
      grid.querySelectorAll(".tile.locked").forEach((a) => {
        const it = state.items[+a.dataset.i];
        a.classList.remove("locked", "loaded");
        a.querySelector(".reveal")?.remove();
        a.querySelector("img").src = it.thumb;
      });
      updateAgeToggle();
      if (then) then();
    };
    $("#age-no").onclick = () => { modal.hidden = true; };
  }

  // ---------------------------------------------------------- viewer
  function openAt(list, i, push) {
    const it = list[i];
    if (!it) return;
    if (locked(it)) { askAge(() => openAt(list, i, push)); return; }
    state.list = list; state.idx = i;
    viewer.hidden = false;
    document.body.classList.add("viewing");
    if (!isShare) {
      const url = `/p/${it.id}`;
      if (push && !state.pushed) { history.pushState({ viewer: true }, "", url); state.pushed = true; }
      else history.replaceState(history.state, "", url);
    }
    show();
  }
  function show() {
    const list = state.list, i = state.idx, it = list[i];
    if (locked(it)) { askAge(show); return; }
    vImg.style.opacity = "0.35";
    vImg.src = it.thumb;
    vImg.alt = it.title || "";
    const big = new Image();
    big.onload = () => { if (state.list === list && state.idx === i) { vImg.src = it.large; vImg.style.opacity = "1"; } };
    big.onerror = () => { vImg.style.opacity = "1"; };
    big.src = it.large;
    vImg.onload = () => { if (vImg.src.endsWith(it.thumb)) vImg.style.opacity = "1"; };

    updateNav();
    const dl = $("#v-download");
    if (it.download) { dl.href = it.download; dl.hidden = false; } else dl.hidden = true;
    renderMeta(it);
    loadDetails(it);
    if (!isShare) history.replaceState(history.state, "", `/p/${it.id}`);
    // preload neighbours
    for (const j of [i + 1, i - 1]) if (list[j] && !locked(list[j])) { new Image().src = list[j].large; loadDetails(list[j]); }
    if (list === state.items && i >= list.length - 4) loadMore();
  }
  function updateNav() {
    const list = state.list, i = state.idx;
    if (!list) return;
    const total = list === state.items && state.more ? `${list.length}+` : list.length;
    $("#v-count").textContent = list.length > 1 ? `${i + 1} / ${total}` : "";
    $("#v-prev").disabled = i <= 0;
    $("#v-next").disabled = i >= list.length - 1 && !(list === state.items && state.more);
  }
  // A photo opened from a /p/<id> link starts on its own; once the feed has loaded,
  // join it up so the visitor can keep swiping through the portfolio.
  function adoptFeed() {
    if (viewer.hidden || !state.list || state.list === state.items || state.list.length !== 1) return;
    const j = state.items.findIndex((x) => x.id === state.list[0].id);
    if (j >= 0) { state.list = state.items; state.idx = j; updateNav(); }
  }
  function renderMeta(it) {
    const meta = $("#v-meta");
    const kids = [];
    if (it.title) kids.push(el("h2", {}, it.title));
    if (it.caption) kids.push(el("p", { class: "caption", html: formatCaption(it.caption) }));
    for (const m of it.models) {
      const name = m.url ? el("a", { href: m.url, target: "_blank", rel: "noopener" }, m.name + " ↗") : el("span", {}, m.name);
      const more = isShare ? null : el("a", { class: "more", href: `/model/${m.slug}`, onclick: (e) => filterFromViewer(e, { model: m.slug, model_label: m.name }) }, "More photos");
      kids.push(el("div", { class: "credit" }, el("span", { class: "role" }, "Model"), name, more));
    }
    const row = el("div", { class: "meta-row" });
    const date = formatDate(it.date);
    if (date) row.append(el("span", { class: "date" }, date));
    if (it.album && !isShare) row.append(el("a", { class: "chip", href: `/album/${it.album.slug}`, onclick: (e) => filterFromViewer(e, { album: it.album.slug, album_label: it.album.title }) }, it.album.title));
    for (const t of it.tags) {
      row.append(isShare ? el("span", { class: "chip" }, `#${t.name}`) :
        el("a", { class: "chip", href: `/tag/${t.slug}`, onclick: (e) => filterFromViewer(e, { tag: t.slug, tag_label: t.name }) }, `#${t.name}`));
    }
    if (row.childElementCount) kids.push(row);
    const d = it.details;
    if (d) {
      const line = (vals, label) => vals.length && el("div", { class: "tech-line" },
        label && el("span", { class: "role" }, label), vals.map((v) => el("span", {}, v)));
      const lines = [line(d.gear), line(d.exposure), line(d.original, "Original file")].filter(Boolean);
      if (lines.length) kids.push(el("div", { class: "tech" }, lines));
    }
    meta.replaceChildren(...kids);
  }
  // Camera, exposure and file details come separately, because the server only gives them out
  // for photos this visitor may open (not for blurred 18+ ones in the feed, for example).
  async function loadDetails(it) {
    if (it.details || it.detailsLoading) return;
    it.detailsLoading = true;
    try {
      const r = await fetch(`/api/photo/${it.id}/details` + (isShare ? `?s=${encodeURIComponent(boot.token)}` : ""),
        { credentials: "same-origin" });
      if (r.ok) {
        it.details = await r.json();
        if (!viewer.hidden && state.list[state.idx].id === it.id) renderMeta(it);
      }
    } catch { /* the photo still shows without them; tried again next time it's opened */ }
    it.detailsLoading = false;
  }
  function filterFromViewer(e, f) {
    e.preventDefault();
    closeViewer(false);
    const kind = Object.keys(f).find((k) => !k.endsWith("_label"));
    state.openTab = kind;
    history.replaceState({}, "", filterPath());
    state.pushed = false;
    setFilter(f);
  }
  function step(d) {
    const n = state.idx + d;
    if (n < 0) return;
    if (n >= state.list.length) {
      if (state.list === state.items && state.more) loadMore().then(() => { if (n < state.list.length) step(d); });
      return;
    }
    const go = () => { state.idx = n; show(); };
    // ask before moving onto an 18+ photo, so "Go back" leaves the viewer where it was
    if (locked(state.list[n])) askAge(go); else go();
  }
  function closeViewer(useHistory = true) {
    if (viewer.hidden) return;
    viewer.hidden = true;
    document.body.classList.remove("viewing");
    vImg.removeAttribute("src");
    if (!isShare && useHistory) {
      if (state.pushed) { state.pushed = false; history.back(); }
      else history.replaceState({}, "", filterPath());
    }
    // bring the tile we stopped on into view
    const it = state.list && state.list[state.idx];
    if (it && state.list === state.items) {
      const t = grid.querySelector(`.tile[data-i="${state.idx}"]`);
      if (t) {
        const r = t.getBoundingClientRect();
        if (r.bottom < 0 || r.top > window.innerHeight) t.scrollIntoView({ block: "center" });
      }
    }
  }

  $("#v-close").addEventListener("click", () => closeViewer());
  $("#v-prev").addEventListener("click", () => step(-1));
  $("#v-next").addEventListener("click", () => step(1));
  $("#v-info").addEventListener("click", () => viewer.classList.toggle("no-info"));
  $("#v-stage").addEventListener("click", (e) => {
    if (e.target.closest(".nav-btn")) return;
    // tap left/right third to navigate, middle closes
    const x = e.clientX / window.innerWidth;
    if (x < 0.3) step(-1); else if (x > 0.7) step(1); else closeViewer();
  });
  document.addEventListener("keydown", (e) => {
    if (!$("#age-modal").hidden) { if (e.key === "Escape") $("#age-modal").hidden = true; return; }
    if (viewer.hidden) return;
    if (e.key === "Escape") closeViewer();
    else if (e.key === "ArrowLeft") step(-1);
    else if (e.key === "ArrowRight") step(1);
    else if (e.key.toLowerCase() === "i") viewer.classList.toggle("no-info");
  });
  // swipe
  let tx = null, ty = null;
  viewer.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1) { tx = null; return; }
    tx = e.touches[0].clientX; ty = e.touches[0].clientY;
  }, { passive: true });
  viewer.addEventListener("touchend", (e) => {
    if (tx === null || (window.visualViewport && window.visualViewport.scale > 1.05)) return;
    const dx = e.changedTouches[0].clientX - tx, dy = e.changedTouches[0].clientY - ty;
    tx = null;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.3) step(dx < 0 ? 1 : -1);
    else if (dy > 90 && Math.abs(dy) > Math.abs(dx) * 1.5) closeViewer();
  }, { passive: true });

  window.addEventListener("popstate", () => {
    if (isShare) return;
    const m = location.pathname.match(/^\/p\/(\d+)/);
    if (m) {
      const i = state.items.findIndex((x) => x.id === +m[1]);
      if (i >= 0) { state.pushed = false; openAt(state.items, i, false); }
      return;
    }
    if (!viewer.hidden) { state.pushed = false; closeViewer(false); }
    const f = location.pathname.match(/^\/(album|model|tag)\/([^/]+)/);
    const cur = filterPath();
    if (location.pathname !== cur) {
      const label = f && state.filters ? (state.filters[f[1] + "s"].find((x) => x.slug === f[2]) || {}).name : null;
      state.openTab = f ? f[1] : null;
      setFilter(f ? { [f[1]]: f[2], [f[1] + "_label"]: label || f[2] } : null, false);
    }
  });

  // ---------------------------------------------------------- start
  const y = $("#year"); if (y) y.textContent = new Date().getFullYear();
  if (isShare && boot.locked) return;
  loadFilters();
  loadMore();
  if (boot.initial) {
    // opened via a /p/<id> link: show that photo straight away, then fall back to the feed on close
    const it = boot.initial;
    state.pushed = false;
    openAt([it], 0, false);
  }
})();
