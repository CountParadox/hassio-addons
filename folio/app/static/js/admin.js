/* Folio admin */
(() => {
  "use strict";
  const boot = JSON.parse(document.getElementById("boot").textContent);
  const $ = (s, r = document) => r.querySelector(s);
  const main = $("#a-main");

  const state = {
    tab: location.hash.slice(1) || "photos",
    photos: [], meta: { albums: [], models: [], tags: [] }, shares: [], settings: null,
    selected: new Set(), q: "", album: "", status: "", editing: null, pendingShareIds: null,
  };

  // ------------------------------------------------------------ helpers
  function el(tag, attrs = {}, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") e.className = v;
      else if (k === "html") e.innerHTML = v;
      else if (k === "value") e.value = v;
      else if (k === "checked") e.checked = !!v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k);
    return e;
  }
  async function api(method, url, body) {
    const opts = { method, credentials: "same-origin", headers: { "x-folio": "1" } };
    if (body instanceof FormData) opts.body = body;
    else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers["content-type"] = "application/json"; }
    const r = await fetch(url, opts);
    if (r.status === 401) { location.href = "/admin/login"; throw new Error("Logged out"); }
    const data = r.headers.get("content-type")?.includes("json") ? await r.json() : {};
    if (!r.ok) throw new Error(data.detail || `Request failed (${r.status})`);
    return data;
  }
  let toastT;
  function toast(msg, err = false) {
    const t = $("#toast");
    t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
    clearTimeout(toastT); toastT = setTimeout(() => (t.hidden = true), err ? 5000 : 2200);
  }
  const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };
  const field = (label, input) => el("label", { class: "field" }, el("span", {}, label), input);
  const check = (label, input) => el("label", { class: "check" }, input, label);

  function tokenInput(values, suggestions, placeholder) {
    const vals = [...values];
    const listId = "dl" + Math.random().toString(36).slice(2);
    const wrap = el("div", { class: "tokens" });
    const input = el("input", { type: "text", list: listId, placeholder });
    const dl = el("datalist", { id: listId }, suggestions.map((s) => el("option", { value: s })));
    function add(v) {
      v = v.trim().replace(/^#/, "");
      if (v && !vals.some((x) => x.toLowerCase() === v.toLowerCase())) vals.push(v);
      input.value = ""; render();
    }
    function render() {
      wrap.querySelectorAll(".token").forEach((t) => t.remove());
      vals.forEach((v, i) => wrap.insertBefore(el("span", { class: "token" }, v,
        el("button", { type: "button", title: "Remove", onclick: () => { vals.splice(i, 1); render(); } }, "×")), input));
    }
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === ",") { if (input.value.trim()) { e.preventDefault(); add(input.value); } }
      else if (e.key === "Backspace" && !input.value && vals.length) { vals.pop(); render(); }
    });
    input.addEventListener("change", () => { if (suggestions.includes(input.value)) add(input.value); });
    input.addEventListener("blur", () => { if (input.value.trim()) add(input.value); });
    wrap.append(input, dl);
    wrap.addEventListener("click", (e) => { if (e.target === wrap) input.focus(); });
    render();
    return { el: wrap, get: () => { if (input.value.trim()) add(input.value); return vals; } };
  }

  async function loadMeta() { state.meta = await api("GET", "/api/admin/meta"); }
  async function loadPhotos() { state.photos = (await api("GET", "/api/admin/photos")).items; }
  const albumFolders = () => [...new Set(state.meta.albums.map((a) => a.folder))].sort();

  // ------------------------------------------------------------ tabs
  function setTab(t) {
    state.tab = t;
    history.replaceState(null, "", "#" + t);
    document.querySelectorAll("#a-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === t));
    render();
  }
  document.querySelectorAll("#a-tabs button").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
  window.addEventListener("hashchange", () => { const t = location.hash.slice(1); if (t && t !== state.tab) setTab(t); });
  function render() {
    main.replaceChildren();
    ({ photos: renderPhotos, upload: renderUpload, models: renderModels, tags: renderTags,
       albums: renderAlbums, shares: renderShares, settings: renderSettings }[state.tab] || renderPhotos)();
    updateToTop();
  }

  // ------------------------------------------------------------ photos
  function filtered() {
    const q = state.q.toLowerCase();
    return state.photos.filter((p) => {
      if (state.album === "__none" ? p.album_folder : state.album && p.album_folder !== state.album) return false;
      switch (state.status) {
        case "public": if (p.hidden || p.missing || p.private) return false; break;
        case "private": if (!p.private) return false; break;
        case "hidden": if (!p.hidden) return false; break;
        case "nsfw": if (!p.nsfw) return false; break;
        case "sfw": if (p.nsfw) return false; break;
        case "nomodel": if (p.models.length) return false; break;
        case "nocaption": if (p.caption) return false; break;
        case "missing": if (!p.missing) return false; break;
      }
      if (!q) return true;
      return [p.title, p.caption, p.path, ...p.models.map((m) => m.name), ...p.tags.map((t) => t.name)]
        .join(" ").toLowerCase().includes(q);
    });
  }

  function renderPhotos() {
    const albums = albumFolders();
    const list = filtered();
    const search = el("input", { type: "search", placeholder: "Search captions, models, tags…", value: state.q });
    search.addEventListener("input", () => { state.q = search.value; drawCards(); });
    const albumSel = el("select", { onchange: (e) => { state.album = e.target.value; render(); } },
      el("option", { value: "" }, "All albums"), el("option", { value: "__none" }, "No album"),
      albums.map((a) => el("option", { value: a }, a)));
    albumSel.value = state.album;
    const statusSel = el("select", { onchange: (e) => { state.status = e.target.value; render(); } },
      [["", "Any status"], ["public", "Public"], ["private", "Private"], ["hidden", "Hidden"], ["nsfw", "18+"], ["sfw", "Not 18+"],
       ["nomodel", "No model credited"], ["nocaption", "No caption"], ["missing", "Missing file"]]
        .map(([v, l]) => el("option", { value: v }, l)));
    statusSel.value = state.status;

    main.append(
      el("h2", {}, "Photos"),
      el("p", { class: "hint" }, "Click a photo to edit it. Tick the circles to select several and change them together. ",
        "New files dropped into ", el("code", {}, boot.photosDir), " show up automatically within a minute.",
        boot.readOnly ? " The photos folder is read-only, so moving and deleting files is turned off; use Hide instead." : ""),
      el("div", { class: "toolbar" }, search, albumSel, statusSel,
        el("button", { class: "btn btn-sm", onclick: () => { list.forEach((p) => state.selected.add(p.id)); render(); } }, "Select all shown"),
        el("button", { class: "btn btn-sm", onclick: guard(async () => {
          const r = await api("POST", "/api/admin/rescan");
          await Promise.all([loadPhotos(), loadMeta()]); render();
          toast(r.busy ? "A scan is already running" : `Scan done: ${r.added} new, ${r.moved} moved, ${r.missing} missing`);
        }) }, "Rescan folder"),
        el("span", { class: "count", id: "count" })),
      el("div", { id: "bulk" }),
      el("div", { class: "cards", id: "cards" }));
    drawBulk();
    drawCards();
  }

  function drawCards() {
    const box = $("#cards");
    if (!box) return;
    const list = filtered();
    $("#count").textContent = `${list.length} of ${state.photos.length} photos`;
    box.replaceChildren(...list.map(card));
    if (!state.photos.length) box.replaceChildren(el("p", { class: "hint" }, "No photos yet. Use the Upload tab, or copy JPEGs into the photos folder."));
  }

  function card(p) {
    const c = el("div", { class: "card" + (state.selected.has(p.id) ? " sel" : ""), "data-id": p.id });
    const flags = el("div", { class: "flags" },
      p.missing && el("span", { class: "flag missing" }, "MISSING"),
      p.nsfw && el("span", { class: "flag nsfw" }, "18+"),
      p.hidden && el("span", { class: "flag hidden" }, "HIDDEN"),
      p.private && el("span", { class: "flag private" }, "PRIVATE"),
      p.pinned && el("span", { class: "flag pinned" }, "PINNED"));
    const pick = el("span", { class: "pick", title: "Select" });
    c.append(
      el("div", { class: "thumb" }, p.missing ? null : el("img", { src: p.thumb, loading: "lazy", alt: "" })),
      flags, pick,
      el("div", { class: "info" },
        el("div", { class: "t" }, p.title || p.path.split("/").pop()),
        el("div", { class: "sub" }, p.models.map((m) => m.name).join(", ") || p.album_folder || "—")));
    c.addEventListener("click", (e) => {
      if (e.target === pick || e.shiftKey || e.ctrlKey || e.metaKey || state.selected.size) {
        state.selected.has(p.id) ? state.selected.delete(p.id) : state.selected.add(p.id);
        c.classList.toggle("sel");
        drawBulk();
      } else openEditor(p.id);
    });
    return c;
  }

  // "Back to top" button while photos are selected, so the bulk actions are one tap away
  const toTop = el("button", { class: "btn btn-sm btn-accent to-top", hidden: true,
    onclick: () => window.scrollTo({ top: 0, behavior: "smooth" }) }, "↑ Back to top");
  document.body.append(toTop);
  function updateToTop() {
    const box = $("#bulk");
    const barVisible = box && box.getBoundingClientRect().bottom > 0;
    toTop.hidden = !(box && state.selected.size && !barVisible);
    if (!toTop.hidden) toTop.textContent = `↑ ${state.selected.size} selected: back to top`;
  }
  window.addEventListener("scroll", updateToTop, { passive: true });

  function drawBulk() {
    const box = $("#bulk");
    if (!box) { updateToTop(); return; }
    const n = state.selected.size;
    if (!n) { box.replaceChildren(); updateToTop(); return; }
    const ids = [...state.selected];
    const act = (action, value) => guard(async () => {
      await api("POST", "/api/admin/photos/bulk", { ids, action, value });
      state.selected.clear();  // done with this batch
      await Promise.all([loadPhotos(), loadMeta()]); render();
      toast(`Done: ${ids.length} photo(s) updated`);
    });
    const ask = (action, q, list) => () => {
      const v = prompt(q + (list && list.length ? `\n\nExisting: ${list.join(", ")}` : ""));
      if (v !== null) act(action, v)();
    };
    box.replaceChildren(el("div", { class: "bulkbar" },
      el("strong", {}, `${n} selected`),
      el("button", { class: "btn btn-sm", onclick: act("nsfw_on") }, "Mark 18+"),
      el("button", { class: "btn btn-sm", onclick: act("nsfw_off") }, "Unmark 18+"),
      el("button", { class: "btn btn-sm", onclick: act("hide") }, "Hide"),
      el("button", { class: "btn btn-sm", onclick: act("show") }, "Publish"),
      el("button", { class: "btn btn-sm", onclick: act("private_on") }, "Make private"),
      el("button", { class: "btn btn-sm", onclick: act("private_off") }, "Make public"),
      el("button", { class: "btn btn-sm", onclick: act("pin") }, "Pin"),
      el("button", { class: "btn btn-sm", onclick: act("unpin") }, "Unpin"),
      el("button", { class: "btn btn-sm", onclick: ask("add_tag", "Tag to add:", state.meta.tags.map((t) => t.name)) }, "Add tag…"),
      el("button", { class: "btn btn-sm", onclick: ask("add_model", "Model to credit:", state.meta.models.map((m) => m.name)) }, "Add model…"),
      el("button", { class: "btn btn-sm", onclick: ask("move", "Move to album folder (leave empty for no album):", albumFolders()) }, "Move to album…"),
      el("button", { class: "btn btn-sm btn-accent", onclick: () => { state.pendingShareIds = ids; setTab("shares"); } }, "Share with someone…"),
      el("button", { class: "btn btn-sm btn-danger", onclick: () => {
        if (confirm(`Move ${n} photo(s) to the .trash folder and remove them from the site?`)) act("delete")();
      } }, "Delete"),
      el("button", { class: "btn btn-sm", onclick: () => { state.selected.clear(); render(); } }, "Clear selection")));
    updateToTop();
  }

  // ------------------------------------------------------------ editor
  function openEditor(id) {
    closeEditor();
    const p = state.photos.find((x) => x.id === id);
    if (!p) return;
    state.editing = id;
    const list = filtered();
    const idx = list.findIndex((x) => x.id === id);

    const title = el("input", { type: "text", value: p.title, placeholder: "Optional" });
    const caption = el("textarea", { placeholder: "Write a caption. @handles and links become clickable." }, p.caption);
    caption.value = p.caption;
    const models = tokenInput(p.models.map((m) => m.name), state.meta.models.map((m) => m.name), "Add model, press Enter");
    const tags = tokenInput(p.tags.map((t) => t.name), state.meta.tags.map((t) => t.name), "Add tag, press Enter");
    const folders = albumFolders();
    const album = el("select", {}, el("option", { value: "" }, "(no album)"), folders.map((f) => el("option", { value: f }, f)),
      el("option", { value: "__new" }, "New album…"));
    album.value = p.album_folder;
    album.addEventListener("change", () => {
      if (album.value === "__new") {
        const name = (prompt("New album name:") || "").trim();
        if (name) { album.insertBefore(el("option", { value: name }, name), album.lastChild); album.value = name; }
        else album.value = p.album_folder;
      }
    });
    const date = el("input", { type: "datetime-local", value: (p.date || "").slice(0, 16) });
    const nsfw = el("input", { type: "checkbox", checked: p.nsfw });
    const hidden = el("input", { type: "checkbox", checked: p.hidden });
    const priv = el("input", { type: "checkbox", checked: p.private });
    const pinned = el("input", { type: "checkbox", checked: p.pinned });

    async function save() {
      const body = {
        title: title.value, caption: caption.value, models: models.get(), tags: tags.get(),
        date: date.value ? date.value + (date.value.length === 16 ? ":00" : "") : p.date,
        nsfw: nsfw.checked, hidden: hidden.checked, private: priv.checked, pinned: pinned.checked, album_folder: album.value,
      };
      const updated = await api("PATCH", `/api/admin/photos/${id}`, body);
      const i = state.photos.findIndex((x) => x.id === id);
      state.photos[i] = updated;
      await loadMeta();
      const c = document.querySelector(`.card[data-id="${id}"]`);
      if (c) c.replaceWith(card(updated));
      toast("Saved");
    }
    const go = (d) => { const n = list[idx + d]; if (n) openEditor(n.id); };
    const saveNext = guard(async () => { await save(); if (list[idx + 1]) go(1); else closeEditor(); });

    const drawer = el("div", { class: "drawer", role: "dialog" },
      el("div", { class: "drawer-head" },
        el("span", { class: "path", title: p.path }, p.path),
        !p.hidden && !p.missing && el("a", { class: "btn btn-sm", href: `/p/${p.id}`, target: "_blank" }, "Open on site ↗"),
        el("button", { class: "btn btn-sm", onclick: closeEditor }, "Close")),
      el("div", { class: "drawer-body" },
        el("div", { class: "preview" }, p.missing ? el("p", { class: "hint" }, "File missing on disk") : el("img", { src: p.large, alt: "" })),
        el("div", {},
          field("Title", title),
          field("Caption", caption),
          field("Models (credited with a link to their page)", models.el),
          field("Tags", tags.el),
          field("Album (moves the file into that folder)", album),
          field("Date (feed is sorted newest first)", date),
          check("18+ (blurred until the visitor confirms their age)", nsfw),
          check("Private (only visitors with the password see it)", priv),
          check("Hidden (not shown on the public site)", hidden),
          check("Pinned to the top of the feed", pinned),
          el("p", { class: "hint" }, `${p.w} × ${p.h}px · added ${(p.added_at || "").slice(0, 10)}`))),
      el("div", { class: "drawer-foot" },
        el("button", { class: "btn btn-sm btn-danger", onclick: guard(async () => {
          if (!confirm("Move this photo to the .trash folder and remove it from the site?")) return;
          await api("DELETE", `/api/admin/photos/${id}`);
          state.photos = state.photos.filter((x) => x.id !== id);
          closeEditor(); drawCards(); toast("Moved to trash");
        }) }, "Delete"),
        el("span", { class: "spacer" }),
        el("button", { class: "btn btn-sm", disabled: idx <= 0, onclick: () => go(-1) }, "← Prev"),
        el("button", { class: "btn btn-sm", disabled: idx >= list.length - 1, onclick: () => go(1) }, "Next →"),
        el("button", { class: "btn btn-sm", onclick: guard(save) }, "Save"),
        el("button", { class: "btn btn-sm btn-accent", title: "Ctrl+Enter", onclick: saveNext }, "Save & next")));
    const bg = el("div", { class: "drawer-bg", onclick: closeEditor });
    drawer.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); saveNext(); }
      if (e.key === "Escape") closeEditor();
    });
    document.body.append(bg, drawer);
    (p.caption ? title : caption).focus();
  }
  function closeEditor() {
    document.querySelectorAll(".drawer, .drawer-bg").forEach((e) => e.remove());
    state.editing = null;
  }

  // ------------------------------------------------------------ upload
  function renderUpload() {
    if (boot.unavailable) {
      main.append(el("h2", {}, "Upload"), el("div", { class: "panel" },
        el("p", { style: "margin:0" }, "Uploads are paused because the photos folder isn't reachable right now: ", boot.unavailable),
        el("p", { class: "hint", style: "margin:10px 0 0" }, "Folio keeps retrying by itself. Reload this page once it's back.")));
      return;
    }
    if (boot.readOnly) {
      main.append(el("h2", {}, "Upload"), el("div", { class: "panel" }, el("p", { style: "margin:0" }, boot.readOnlyMsg),
        el("p", { class: "hint", style: "margin:10px 0 0" }, "Copy new photos onto the share. They appear here within a minute.")));
      return;
    }
    const folders = albumFolders();
    const album = el("input", { type: "text", list: "albums-dl", placeholder: "Leave empty for no album" });
    const nsfw = el("input", { type: "checkbox" });
    const hidden = el("input", { type: "checkbox" });
    const priv = el("input", { type: "checkbox" });
    const fileInput = el("input", { type: "file", multiple: true, accept: "image/jpeg,image/png,image/webp", hidden: true });
    const list = el("div", { class: "uploads" });
    const zone = el("div", { class: "dropzone", onclick: () => fileInput.click() },
      el("strong", {}, "Drop photos here"), "or click to choose files (JPEG, PNG or WebP)");
    zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("over"));
    zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("over"); queue(e.dataTransfer.files); });
    fileInput.addEventListener("change", () => { queue(fileInput.files); fileInput.value = ""; });

    let chain = Promise.resolve();
    function queue(files) {
      for (const f of files) {
        const bar = el("progress", { max: 100, value: 0 });
        const st = el("span", { class: "st" }, "waiting");
        list.append(el("div", { class: "upl" }, el("span", { class: "name" }, f.name), bar, st));
        const opts = { album: album.value.trim(), nsfw: nsfw.checked, hidden: hidden.checked, private: priv.checked };
        chain = chain.then(() => upload(f, opts, bar, st));
      }
      chain = chain.then(async () => { await Promise.all([loadPhotos(), loadMeta()]); });
    }
    function upload(f, opts, bar, st) {
      return new Promise((resolve) => {
        const fd = new FormData();
        fd.append("file", f); fd.append("album", opts.album);
        fd.append("nsfw", opts.nsfw ? "1" : "0"); fd.append("hidden", opts.hidden ? "1" : "0"); fd.append("private", opts.private ? "1" : "0");
        const x = new XMLHttpRequest();
        x.open("POST", "/api/admin/upload");
        x.setRequestHeader("x-folio", "1");
        st.textContent = "uploading";
        x.upload.onprogress = (e) => { if (e.lengthComputable) bar.value = (e.loaded / e.total) * 100; };
        x.onload = () => {
          if (x.status >= 200 && x.status < 300) { bar.value = 100; st.textContent = "done"; st.className = "st ok"; }
          else {
            let msg = "failed";
            try { msg = JSON.parse(x.responseText).detail || msg; } catch {}
            st.textContent = "error"; st.title = msg; st.className = "st err"; toast(`${f.name}: ${msg}`, true);
          }
          resolve();
        };
        x.onerror = () => { st.textContent = "error"; st.className = "st err"; resolve(); };
        x.send(fd);
      });
    }
    main.append(
      el("h2", {}, "Upload"),
      el("p", { class: "hint" }, "Uploaded files are saved into the photos folder (inside the album's subfolder), exactly like copying them there yourself. ",
        "Tip: any folder with “18+” or “nsfw” in its name has its photos marked 18+ automatically."),
      el("div", { class: "panel" },
        el("div", { class: "row" },
          el("div", { class: "grow" }, field("Album", album)),
          el("datalist", { id: "albums-dl" }, folders.map((f) => el("option", { value: f })))),
        check("Mark these uploads as 18+", nsfw),
        check("Make these private (password needed to see them)", priv),
        check("Keep hidden until I publish them", hidden)),
      zone, fileInput, list);
  }

  // ------------------------------------------------------------ models / tags
  function renderModels() {
    const name = el("input", { type: "text", placeholder: "Name" });
    const url = el("input", { type: "url", placeholder: "https://instagram.com/…" });
    main.append(
      el("h2", {}, "Models"),
      el("p", { class: "hint" }, "Each model gets a filter page at /model/name. Their link appears on every photo they're credited on."),
      el("div", { class: "panel" }, el("h3", {}, "Add a model"),
        el("div", { class: "row" }, el("div", { class: "grow" }, name), el("div", { class: "grow" }, url),
          el("button", { class: "btn btn-sm btn-accent", onclick: guard(async () => {
            if (!name.value.trim()) return;
            await api("POST", "/api/admin/models", { name: name.value, url: url.value });
            await loadMeta(); render(); toast("Model added");
          }) }, "Add"))),
      el("table", { class: "list" },
        el("thead", {}, el("tr", {}, el("th", {}, "Name"), el("th", {}, "Link (Instagram, portfolio…)"), el("th", {}, "Photos"), el("th", {}))),
        el("tbody", {}, state.meta.models.map((m) => {
          const n = el("input", { type: "text", value: m.name });
          const u = el("input", { type: "url", value: m.url, placeholder: "https://…" });
          return el("tr", {},
            el("td", {}, n), el("td", {}, u), el("td", { class: "n" }, String(m.n)),
            el("td", { class: "acts" },
              el("a", { class: "btn btn-sm", href: `/model/${m.slug}`, target: "_blank" }, "View"), " ",
              el("button", { class: "btn btn-sm", onclick: guard(async () => {
                await api("PATCH", `/api/admin/named/models/${m.id}`, { name: n.value, url: u.value });
                await Promise.all([loadMeta(), loadPhotos()]); render(); toast("Saved");
              }) }, "Save"), " ",
              el("button", { class: "btn btn-sm btn-accent", title: "Make a private download link with all their photos", onclick: () => {
                state.pendingShareIds = null; state.pendingShareModel = m; setTab("shares");
              } }, "Share"), " ",
              el("button", { class: "btn btn-sm btn-danger", onclick: guard(async () => {
                if (!confirm(`Delete ${m.name}? Photos stay; only the credit is removed.`)) return;
                await api("DELETE", `/api/admin/named/models/${m.id}`);
                await Promise.all([loadMeta(), loadPhotos()]); render();
              }) }, "Delete")));
        }))));
  }

  function renderTags() {
    main.append(el("h2", {}, "Tags"),
      el("p", { class: "hint" }, "Add tags from the photo editor. Rename or remove them here."),
      el("table", { class: "list" },
        el("thead", {}, el("tr", {}, el("th", {}, "Tag"), el("th", {}, "Photos"), el("th", {}))),
        el("tbody", {}, state.meta.tags.map((t) => {
          const n = el("input", { type: "text", value: t.name });
          return el("tr", {}, el("td", {}, n), el("td", { class: "n" }, String(t.n)),
            el("td", { class: "acts" },
              el("button", { class: "btn btn-sm", onclick: guard(async () => {
                await api("PATCH", `/api/admin/named/tags/${t.id}`, { name: n.value });
                await Promise.all([loadMeta(), loadPhotos()]); render(); toast("Saved");
              }) }, "Rename"), " ",
              el("button", { class: "btn btn-sm btn-danger", onclick: guard(async () => {
                if (!confirm(`Delete tag “${t.name}”?`)) return;
                await api("DELETE", `/api/admin/named/tags/${t.id}`);
                await Promise.all([loadMeta(), loadPhotos()]); render();
              }) }, "Delete")));
        }))));
  }

  function renderAlbums() {
    main.append(el("h2", {}, "Albums"),
      el("p", { class: "hint" }, "Albums are the sub-folders of your photos folder. Create one by uploading into a new album name or by making a folder. ",
        "Here you can give them a display title and order (lower numbers first)."),
      el("table", { class: "list" },
        el("thead", {}, el("tr", {}, el("th", {}, "Folder"), el("th", {}, "Title"), el("th", {}, "Description"), el("th", {}, "Order"), el("th", {}, "Photos"), el("th", {}))),
        el("tbody", {}, state.meta.albums.map((a) => {
          const t = el("input", { type: "text", value: a.title });
          const d = el("input", { type: "text", value: a.description, placeholder: "Shown on the album page" });
          const s = el("input", { type: "number", value: a.sort, style: "width:80px;min-width:0" });
          return el("tr", {}, el("td", {}, a.folder), el("td", {}, t), el("td", {}, d), el("td", {}, s), el("td", { class: "n" }, String(a.n)),
            el("td", { class: "acts" }, el("button", { class: "btn btn-sm", onclick: guard(async () => {
              await api("PATCH", `/api/admin/albums/${a.id}`, { title: t.value, description: d.value, sort: s.value });
              await loadMeta(); render(); toast("Saved");
            }) }, "Save")));
        }))));
  }

  // ------------------------------------------------------------ shares
  async function renderShares() {
    const title = el("input", { type: "text", placeholder: "e.g. Studio shoot with Alex, March" });
    const message = el("textarea", { placeholder: "Optional note shown at the top of the page" });
    const password = el("input", { type: "text", placeholder: "Optional", autocomplete: "off" });
    const expires = el("select", {}, [["", "Never"], ["7", "7 days"], ["30", "30 days"], ["90", "90 days"], ["365", "1 year"]]
      .map(([v, l]) => el("option", { value: v }, l)));
    const allowDl = el("input", { type: "checkbox", checked: true });
    const source = el("select", {},
      state.pendingShareIds && el("option", { value: "sel" }, `The ${state.pendingShareIds.length} photo(s) I selected`),
      el("option", { value: "" }, "Pick a model…"),
      state.meta.models.map((m) => el("option", { value: "m" + m.id }, `All photos of ${m.name} (${m.n})`)));
    if (state.pendingShareModel) { source.value = "m" + state.pendingShareModel.id; title.value = `Photos for ${state.pendingShareModel.name}`; }
    else if (state.pendingShareIds) source.value = "sel";

    const listBox = el("div", {}, el("p", { class: "hint" }, "Loading…"));
    main.append(el("h2", {}, "Share links"),
      el("p", { class: "hint" }, "Make a private link for a model or client. They can view the photos, including hidden ones, and download full-resolution copies with location data removed. No account needed."),
      el("div", { class: "panel" }, el("h3", {}, "New share link"),
        field("Photos", source), field("Title", title), field("Message", message),
        el("div", { class: "row" }, el("div", { class: "grow" }, field("Password", password)), el("div", { class: "grow" }, field("Expires", expires))),
        check("Allow full-resolution downloads", allowDl),
        el("button", { class: "btn btn-accent", onclick: guard(async () => {
          const body = { title: title.value, message: message.value, password: password.value,
            expires_days: expires.value ? +expires.value : null, allow_download: allowDl.checked, photo_ids: [] };
          if (source.value === "sel") body.photo_ids = state.pendingShareIds;
          else if (source.value.startsWith("m")) body.model_id = +source.value.slice(1);
          else return toast("Choose which photos to share", true);
          await api("POST", "/api/admin/shares", body);
          state.pendingShareIds = null; state.pendingShareModel = null; state.selected.clear();
          render(); toast("Share link created");
        }) }, "Create link")),
      el("h3", {}, "Existing links"), listBox);

    const { items } = await api("GET", "/api/admin/shares");
    if (!items.length) { listBox.replaceChildren(el("p", { class: "hint" }, "No share links yet.")); return; }
    listBox.replaceChildren(el("table", { class: "list" },
      el("thead", {}, el("tr", {}, el("th", {}, "Title"), el("th", {}, "Link"), el("th", {}, "Photos"), el("th", {}, "Details"), el("th", {}))),
      el("tbody", {}, items.map((s) => el("tr", {},
        el("td", {}, s.title),
        el("td", {}, el("span", { class: "share-url" }, s.url)),
        el("td", { class: "n" }, String(s.n)),
        el("td", { class: "n", style: "width:auto" }, [s.has_password ? "Password" : "No password",
          s.allow_download ? "downloads on" : "view only", s.expires_at ? `expires ${s.expires_at.slice(0, 10)}` : "no expiry"].join(" · ")),
        el("td", { class: "acts" },
          el("button", { class: "btn btn-sm", onclick: guard(async () => { await navigator.clipboard.writeText(s.url); toast("Link copied"); }) }, "Copy"), " ",
          el("a", { class: "btn btn-sm", href: s.url, target: "_blank" }, "Open"), " ",
          el("button", { class: "btn btn-sm btn-danger", onclick: guard(async () => {
            if (!confirm(`Delete the share “${s.title}”? The link stops working immediately.`)) return;
            await api("DELETE", `/api/admin/named/shares/${s.id}`); render();
          }) }, "Delete")))))));
  }

  // ------------------------------------------------------------ settings
  function privatePanel(s, box) {
    const pw = el("input", { type: "password", autocomplete: "new-password",
      placeholder: s.visitor_password_set ? "New password (leave empty to keep the current one)" : "Choose a password" });
    const status = el("p", { class: "hint", style: "margin:0 0 12px" },
      s.visitor_password_set ? "A visitor password is set. " : "No visitor password yet, so photos marked Private aren't shown to anyone. ",
      "Mark photos Private in the Photos tab (one by one or several at once). Visitors then see a “🔒 Private photos” link and, ",
      "after entering the password, those photos appear in the feed for 30 days on that device. ",
      "Share links for models keep working without it.");
    const save = (password) => guard(async () => {
      const r = await api("POST", "/api/admin/visitor-password", { password });
      toast(password ? "Visitor password saved" : "Visitor password removed");
      pw.value = ""; state.settings = r; render();
    });
    return el("div", { class: "panel" }, el("h3", {}, "Private viewing"), status,
      el("div", { class: "row" },
        el("div", { class: "grow" }, field("Visitor password", pw)),
        el("button", { class: "btn btn-sm", onclick: () => pw.value.trim() ? save(pw.value)() : toast("Type a password first", true) },
          s.visitor_password_set ? "Change password" : "Set password"),
        s.visitor_password_set && el("button", { class: "btn btn-sm btn-danger", onclick: () => {
          if (confirm("Remove the visitor password? Private photos will be hidden from everyone, and a locked site opens up.")) save("")();
        } }, "Remove")),
      box("lock_site", "Lock the whole site: ask for the visitor password before showing anything"),
      el("p", { class: "hint", style: "margin:4px 0 0" }, "Saved with the “Save settings” button below. Only works once a visitor password is set."));
  }

  async function renderSettings() {
    const s = state.settings = await api("GET", "/api/admin/settings");
    const inputs = {};
    const text = (k, label, ph) => field(label, inputs[k] = el("input", { type: "text", value: s[k], placeholder: ph || "" }));
    const area = (k, label) => { inputs[k] = el("textarea", {}); inputs[k].value = s[k]; return field(label, inputs[k]); };
    const box = (k, label) => check(label, inputs[k] = el("input", { type: "checkbox", checked: s[k] === "1" }));

    const pwCur = el("input", { type: "password", autocomplete: "current-password" });
    const pwNew = el("input", { type: "password", autocomplete: "new-password" });

    main.append(el("h2", {}, "Settings"),
      el("div", { class: "panel" }, el("h3", {}, "Site"),
        el("div", { class: "settings-grid" },
          text("site_name", "Site name"), text("tagline", "Tagline (small text under the name)"),
          text("links_url", "Contact / links page URL", "https://…"), text("links_label", "Link button label"),
          field("Accent colour", inputs.accent = el("input", { type: "color", value: s.accent, style: "height:38px;padding:2px" }))),
        area("bio", "Bio")),
      el("div", { class: "panel" }, el("h3", {}, "18+ and image protection"),
        area("age_gate_text", "Age confirmation message"),
        box("protect_images", "Block right-click, drag and long-press saving of images"),
        box("hotlink_protect", "Block other websites from embedding your images"),
        box("allow_indexing", "Let search engines index the site")),
      el("div", { class: "panel" }, el("h3", {}, "Maintenance"),
        el("p", { class: "hint", style: "margin:0 0 12px" }, "Visitors see a simple “back soon” page with your name and links button. ",
          "It also appears by itself whenever the photos folder or share can't be reached. ",
          el("a", { href: "/?preview=maintenance", target: "_blank" }, "Preview ↗")),
        box("maintenance", "Maintenance mode: show visitors the “back soon” page now"),
        area("maintenance_text", "Message on the “back soon” page")),
      privatePanel(s, box),
      el("div", { class: "panel" }, el("h3", {}, "Watermark and image size"),
        box("watermark_enabled", "Add a text watermark to full-size images"),
        el("div", { class: "settings-grid" },
          text("watermark_text", "Watermark text (defaults to site name)"),
          text("watermark_opacity", "Watermark opacity (0.05 to 1)"),
          text("max_display", "Largest size shown to visitors, in pixels (long edge)"))),
      el("div", { class: "panel" }, el("h3", {}, "Library"),
        box("new_hidden", "New photos start hidden until I publish them"),
        el("div", { class: "row" },
          el("button", { class: "btn btn-sm", onclick: guard(async () => {
            const r = await api("POST", "/api/admin/purge-missing"); await loadPhotos(); toast(`Removed ${r.removed} missing photo(s)`);
          }) }, "Forget photos whose files are missing"))),
      el("div", { class: "row", style: "margin-bottom:24px" },
        el("button", { class: "btn btn-accent", onclick: guard(async () => {
          const body = {};
          for (const [k, inp] of Object.entries(inputs)) body[k] = inp.type === "checkbox" ? (inp.checked ? "1" : "0") : inp.value;
          await api("PUT", "/api/admin/settings", body);
          await loadPhotos();
          toast("Settings saved");
        }) }, "Save settings")),
      el("div", { class: "panel" }, el("h3", {}, "Admin password"),
        boot.envPassword ? el("p", { class: "hint" }, "The password is set in your Docker / add-on config, so change it there.") :
          el("div", {},
            el("div", { class: "row" }, el("div", { class: "grow" }, field("Current password", pwCur)), el("div", { class: "grow" }, field("New password", pwNew))),
            el("button", { class: "btn btn-sm", onclick: guard(async () => {
              await api("POST", "/api/admin/password", { current: pwCur.value, new: pwNew.value });
              pwCur.value = pwNew.value = ""; toast("Password changed");
            }) }, "Change password"))));
  }

  // ------------------------------------------------------------ start
  (async () => {
    try { await Promise.all([loadPhotos(), loadMeta()]); } catch (e) { toast(e.message, true); }
    setTab(state.tab);
  })();
})();
