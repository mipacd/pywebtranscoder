const FFW = (() => {
  let optionsCache = null;
  let openMenuKey = null;
  let modalPlayer = null;
  // Lazy-loaded playback libraries for live HLS / DASH. Point these at
  // /static/js/vendor/... if the server has no internet access.
  const HLS_JS = "https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js";
  const DASH_JS = "https://cdn.jsdelivr.net/npm/dashjs@4/dist/dash.all.min.js";
  const CHART_JS = "https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js";
  const LEAFLET_CSS = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
  const LEAFLET_JS = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
  const CHART_COLORS = ["#4f8cff", "#34c77b", "#e8a13a", "#e5544b", "#a78bfa", "#22d3ee"];
  const SRC_ICON = { upload: "\u2b06 ", url: "\ud83d\udd17 ", youtube: "\u25b6 ",
                     concat: "\u2b06 ", slideshow: "\ud83d\uddbc\ufe0f " };
  const PHASE_LABEL = { download: "downloading", transcode: "transcoding",
                        record: "recording", finalizing: "finalizing" };
  const AUDIO_CHANNEL_LABELS = { mono: "Mono", stereo: "Stereo", "2.1": "2.1",
                                 "5.1": "5.1", "5.1side": "5.1 side", "7.1": "7.1" };
  const IMAGE_VIEWABLE = ["png", "jpg", "webp", "bmp"];
  /* ------------------------------------------------------------- utilities */
  function toast(msg, type = "info") {
    const el = document.getElementById("toast");
    if (!el) return;
    el.textContent = msg;
    el.className = "toast show " + type;
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.className = "toast"; }, 3500);
  }
  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) throw new Error((data && data.error) || res.statusText || "Request failed");
    return data;
  }
  async function getOptions() {
    if (!optionsCache) optionsCache = await api("/api/options");
    return optionsCache;
  }
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const trunc = (s, n = 46) => { s = s || ""; return s.length > n ? s.slice(0, n - 1) + "\u2026" : s; };
  const role = (form, name) => form.querySelector('[data-role="' + name + '"]');
  function fill(target, items, getV, getL) {
    if (!target) return;
    target.innerHTML = "";
    items.forEach((i) => {
      const o = document.createElement("option");
      o.value = getV(i);
      o.textContent = getL(i);
      target.appendChild(o);
    });
  }
  function toggleField(form, name, show) {
    const wrap = role(form, name);
    if (!wrap) return;
    wrap.hidden = !show;
    wrap.querySelectorAll("input,select").forEach((i) => { i.disabled = !show; });
  }
  function setHidden(form, name, hide) {
    const wrap = role(form, name);
    if (wrap) wrap.hidden = hide;
  }
  function setSelect(sel, value) {
    if (!sel || value == null) return;
    if ([...sel.options].some((o) => o.value === value)) sel.value = value;
  }
  const ASPECTS = {
    "2160p": 3840 / 2160, "1440p": 2560 / 1440, "1080p": 1920 / 1080,
    "720p": 1280 / 720, "480p": 854 / 480, "360p": 640 / 360,
  };
  function outputAspect(form) {
    const res = role(form, "resolution").value;
    if (res === "custom") {
      const w = parseInt(role(form, "custom-w").value, 10);
      const h = parseInt(role(form, "custom-h").value, 10);
      if (w > 0 && h > 0) return w / h;
      return 16 / 9;
    }
    return ASPECTS[res] || 16 / 9;
  }
  /* ------------------------------------------------- shared output controls */
  async function setupOptionControls(form) {
    const o = await getOptions();
    const codec = role(form, "codec");
    const accel = role(form, "accel");
    if (!codec || !accel) return;
    fill(codec, o.codecs, (c) => c.id, (c) => c.name);
    fill(role(form, "resolution"), o.resolutions, (r) => r.id, (r) => r.name);
    fill(role(form, "container"), o.containers, (c) => c.id, (c) => c.name);
    fill(role(form, "live-format"), o.live_formats, (f) => f.id, (f) => f.name);
    fill(role(form, "audio"), o.audio_codecs, (a) => a.id, (a) => a.name);
    fill(role(form, "audio-channels"), o.audio_channels, (c) => c.id, (c) => c.name);
    fill(role(form, "image-format"), o.image_formats || [], (f) => f.id, (f) => f.name);
    setSelect(role(form, "audio-channels"), "stereo");
    fill(form.querySelector("#fps-list"), o.framerate_presets, (v) => v, (v) => v);
    const preset = role(form, "preset");
    if (preset) { fill(preset, o.presets, (p) => p, (p) => p); preset.value = "veryfast"; }
    function updateState() {
      const image = !!form._imageMode;               // set by the static-video form
      const val = codec.value;
      const encoding = image || (val !== "copy" && val !== "none");
      const video = encoding && !image;
      const custom = role(form, "resolution").value === "custom";
      setHidden(form, "codec-grid", image);
      setHidden(form, "container-wrap", image);
      toggleField(form, "image-output", image);
      toggleField(form, "accel-wrap", video);
      toggleField(form, "resolution-wrap", encoding);
      toggleField(form, "framerate-wrap", video);
      toggleField(form, "bitrate-wrap", video);
      toggleField(form, "preset-wrap", video && accel.value === "software");
      toggleField(form, "interpolate-wrap", video);
      const showCustom = encoding && custom;
      toggleField(form, "custom-w-wrap", showCustom);
      toggleField(form, "custom-h-wrap", showCustom);
      toggleField(form, "res-x", showCustom);
      if (form._overlay) form._overlay.syncStage();
    }
    form._updateState = updateState;
    function updateAudioChannels() {
      const v = (role(form, "audio") || {}).value;
      toggleField(form, "audio-channels-wrap", v !== "none" && v !== "copy");
    }
    function refreshAccel() {
      updateState();
      if (codec.value === "copy" || codec.value === "none") return;
      const matrix = o.encoder_matrix[codec.value] || {};
      const supported = o.accelerations.filter((a) => matrix[a.id]);
      fill(accel, supported, (a) => a.id, (a) => {
        const m = matrix[a.id];
        return a.name + (m && !m.available ? " \u2014 not detected" : "");
      });
      updateState();
    }
    function refreshContainers() {
      const sel = role(form, "container");
      if (!sel) return;
      const allowed = (o.codec_containers || {})[codec.value] || o.containers.map((c) => c.id);
      const prev = sel.value;
      fill(sel, o.containers.filter((c) => allowed.includes(c.id)), (c) => c.id, (c) => c.name);
      sel.value = allowed.includes(prev) ? prev : allowed[0];
    }
    function refreshAudioOptions() {
      const audioSel = role(form, "audio");
      if (!audioSel) return;
      const containerSel = role(form, "container");
      const formatSel = role(form, "live-format");
      const all = o.audio_codecs.map((a) => a.id);
      let allowed;
      if (containerSel) {
        allowed = (o.container_audio[containerSel.value] || all).slice();
      } else if (formatSel) {
        allowed = (o.live_format_audio[formatSel.value] || all).slice();
        if (formatSel.value === "dash" && (o.dash_webm_codecs || []).includes(codec.value)) {
          allowed = allowed.filter((a) => a === "opus" || a === "copy" || a === "none");
        }
      } else {
        allowed = all.slice();
      }
      [...audioSel.options].forEach((opt) => { opt.disabled = !allowed.includes(opt.value); });
      const cur = audioSel.value;
      let target = cur;
      if (!form._audioTouched) {
        target = (codec.value === "copy" && allowed.includes("copy")) ? "copy" : allowed[0];
      } else if (!allowed.includes(cur)) {
        target = allowed[0];
      }
      if (target && target !== cur) audioSel.value = target;
    }
    function refreshLiveFormat() {
      const lf = role(form, "live-format");
      if (!lf) return;
      const f = o.live_formats.find((x) => x.id === lf.value);
      toggleField(form, "outurl-wrap", !!(f && f.needs_url));
      const hint = role(form, "format-hint");
      if (hint) {
        hint.textContent = !f ? "" : f.needs_url
          ? "Destination example: " + (f.hint || "")
          : "A playback URL is generated automatically by this app.";
      }
      const out = role(form, "outurl");
      if (out) out.placeholder = (f && f.hint) || "";
    }
    function refreshLiveFormatOptions() {
      const lf = role(form, "live-format");
      if (!lf) return;
      const allowed = (o.codec_live_formats || {})[codec.value];
      [...lf.options].forEach((opt) => {
        const f = o.live_formats.find((x) => x.id === opt.value);
        const ok = !allowed || allowed.includes(opt.value);
        opt.disabled = !ok;
        opt.textContent = (f ? f.name : opt.value) +
          (ok ? "" : " \u2014 not available for " + codec.value.toUpperCase());
      });
      const cur = lf.options[lf.selectedIndex];
      if (cur && cur.disabled) {
        const first = [...lf.options].find((x) => !x.disabled);
        if (first) lf.value = first.value;
      }
      refreshLiveFormat();
    }
    /* ---- Super Resolution: swaps the resolution list for a scale-factor list */
    const srChk = role(form, "super-res");
    const sr = o.super_resolution || { available: false, reason: "", scales: [2, 3, 4] };
    if (srChk) {
      srChk.disabled = !sr.available;
      const help = role(form, "sr-help");
      if (help) {
        help.textContent = sr.available
          ? "Upscales with ffmpeg\u2019s sr filter (a CNN model). Very slow on the CPU, especially for video."
          : "Super Resolution is unavailable: " + (sr.reason || "the sr filter is missing") + ".";
      }
    }
    let resBeforeSr = "original";
    function applySuperRes() {
      const sel = role(form, "resolution");
      const label = role(form, "resolution-label");
      const on = !!(srChk && srChk.checked);
      if (!sel || on === !!form._srOn) return;
      form._srOn = on;
      if (on) {
        resBeforeSr = sel.value;
        fill(sel, sr.scales, (s) => s + "x", (s) => s + "x");
        sel.value = "2x";
        if (label) label.textContent = "Scale factor";
      } else {
        fill(sel, o.resolutions, (r) => r.id, (r) => r.name);
        setSelect(sel, resBeforeSr);
        if (label) label.textContent = "Resolution";
      }
      updateState();
    }
    if (srChk) srChk.addEventListener("change", applySuperRes);
    function onCodecChange() {
      refreshAccel();
      refreshContainers();
      refreshLiveFormatOptions();
      refreshAudioOptions();
    }
    codec.addEventListener("change", onCodecChange);
    accel.addEventListener("change", updateState);
    role(form, "resolution").addEventListener("change", updateState);
    [role(form, "custom-w"), role(form, "custom-h")].forEach((i) => {
      if (i) i.addEventListener("input", () => form._overlay && form._overlay.syncStage());
    });
    const lf = role(form, "live-format");
    if (lf) lf.addEventListener("change", () => { refreshLiveFormat(); refreshAudioOptions(); });
    const containerSel = role(form, "container");
    if (containerSel) containerSel.addEventListener("change", refreshAudioOptions);
    const audioSel = role(form, "audio");
    if (audioSel) audioSel.addEventListener("change", () => {
      form._audioTouched = true;
      updateAudioChannels();
    });
    onCodecChange();
  }
  /* --------------------------------------------------------- overlay editor */
  function setupOverlayEditor(form) {
    const stage = role(form, "overlay-stage");
    if (!stage) return null;
    const editor = role(form, "overlay-editor");
    const list = role(form, "overlay-list");
    const filesHost = role(form, "overlay-files");
    const jsonInput = role(form, "overlays-json");
    const fmtBar = role(form, "datetime-formats");
    const note = role(form, "overlay-unavailable");
    const addImg = role(form, "add-image-overlay");
    const addTxt = role(form, "add-text-overlay");
    const addDt = role(form, "add-datetime-overlay");
    const opts = optionsCache || {};
    const dtFormats = opts.datetime_formats || [];
    const textInfo = opts.text_overlay || { available: true };
    const TYPE_LABEL = { image: "Image", text: "Text", datetime: "Date/time" };
    const items = [];
    let drag = null;
    const uid = () => "o" + Math.random().toString(36).slice(2, 10);
    /* ---- text helpers (the font-size formula mirrors the server) */
    function formatSample(fmt) {
      const d = new Date();
      const p2 = (n) => String(n).padStart(2, "0");
      const days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
      const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
      return fmt.replace(/%([HMSIpYmdab])/g, (_, c) => {
        switch (c) {
          case "H": return p2(d.getHours());
          case "M": return p2(d.getMinutes());
          case "S": return p2(d.getSeconds());
          case "I": return p2(d.getHours() % 12 || 12);
          case "p": return d.getHours() < 12 ? "AM" : "PM";
          case "Y": return String(d.getFullYear());
          case "m": return p2(d.getMonth() + 1);
          case "d": return p2(d.getDate());
          case "a": return days[d.getDay()];
          case "b": return months[d.getMonth()];
          default: return c;
        }
      });
    }
    const strftimeOf = (it) => {
      const f = dtFormats.find((x) => x.id === it.format);
      return f ? f.strftime : "%H:%M:%S";
    };
    const textOf = (it) => (it.type === "text" ? it.text : formatSample(strftimeOf(it)));
    function fontPx(text, bw, bh) {
      const lines = (text || " ").split("\n");
      const longest = Math.max(1, ...lines.map((l) => l.length));
      return Math.max(4, Math.min(bh / (lines.length * 1.25), bw / (0.6 * longest)));
    }
    /* ---- geometry / rendering */
    const syncStage = () => {
      stage.style.aspectRatio = outputAspect(form).toFixed(6);
      items.forEach(fit);
    };
    function clamp(it) {
      it.w = Math.min(Math.max(it.w, 0.02), 1);
      it.h = Math.min(Math.max(it.h, 0.02), 1);
      it.x = Math.min(Math.max(it.x, 0), 1 - it.w);
      it.y = Math.min(Math.max(it.y, 0), 1 - it.h);
    }
    function fit(it) {
      if (!it.label) return;
      const r = stage.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const text = textOf(it);
      it.label.textContent = text;
      it.label.style.color = it.color;
      it.label.style.fontSize = fontPx(text, it.w * r.width, it.h * r.height).toFixed(2) + "px";
    }
    function render(it) {
      const s = it.box.style;
      s.left = (it.x * 100).toFixed(3) + "%";
      s.top = (it.y * 100).toFixed(3) + "%";
      s.width = (it.w * 100).toFixed(3) + "%";
      s.height = (it.h * 100).toFixed(3) + "%";
      fit(it);
    }
    function serialize() {
      jsonInput.value = JSON.stringify(items.map((it) => {
        const o = { id: it.id, type: it.type,
                    x: +it.x.toFixed(4), y: +it.y.toFixed(4),
                    w: +it.w.toFixed(4), h: +it.h.toFixed(4) };
        if (it.type === "text") { o.text = it.text; o.color = it.color; }
        if (it.type === "datetime") { o.format = it.format; o.color = it.color; }
        return o;
      }));
    }
    function select(it) {
      items.forEach((o) => {
        o.box.classList.toggle("selected", o === it);
        o.row.classList.toggle("selected", o === it);
      });
    }
    /* ---- dragging */
    function down(e, it, mode, dir) {
      e.preventDefault();
      drag = { it, mode, dir, rect: stage.getBoundingClientRect(),
               sx: e.clientX, sy: e.clientY, g: { x: it.x, y: it.y, w: it.w, h: it.h } };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
    }
    function move(e) {
      if (!drag) return;
      const it = drag.it, g = drag.g;
      const dx = (e.clientX - drag.sx) / drag.rect.width;
      const dy = (e.clientY - drag.sy) / drag.rect.height;
      if (drag.mode === "move") { it.x = g.x + dx; it.y = g.y + dy; }
      else {
        if (drag.dir.includes("e")) it.w = g.w + dx;
        if (drag.dir.includes("s")) it.h = g.h + dy;
        if (drag.dir.includes("w")) { it.w = g.w - dx; it.x = g.x + dx; }
        if (drag.dir.includes("n")) { it.h = g.h - dy; it.y = g.y + dy; }
      }
      clamp(it); render(it); serialize();
    }
    function up() {
      drag = null;
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    }
    /* ---- items */
    function removeItem(it) {
      const i = items.indexOf(it);
      if (i >= 0) items.splice(i, 1);
      it.box.remove();
      it.row.remove();
      if (it.fileInput) it.fileInput.remove();
      if (it.url && it.url.startsWith("blob:")) URL.revokeObjectURL(it.url);
      editor.hidden = items.length === 0;
      serialize();
    }
    function addItem(data, fresh) {
      const it = {
        id: data.id || uid(), type: data.type,
        x: data.x, y: data.y, w: data.w, h: data.h,
        text: data.text != null ? data.text : "Text",
        color: data.color || "#ffffff",
        format: data.format || (dtFormats[0] && dtFormats[0].id) || "time_hms",
        filename: data.filename || "", url: data.url || null,
        fileInput: data.fileInput || null, aspect: null, label: null, textEl: null,
      };
      const box = el("div", "overlay-box ov-" + it.type);
      it.box = box;
      if (it.type !== "image") {
        it.label = el("span", "ov-label");
        box.appendChild(it.label);
      }
      ["nw", "ne", "sw", "se"].forEach((dir) => {
        const h = el("span", "ov-handle ov-" + dir);
        h.addEventListener("pointerdown", (e) => { e.stopPropagation(); select(it); down(e, it, "resize", dir); });
        box.appendChild(h);
      });
      box.addEventListener("pointerdown", (e) => {
        if (e.target.classList.contains("ov-handle")) return;
        select(it);
        down(e, it, "move");
      });
      box.addEventListener("dblclick", () => { if (it.textEl) it.textEl.focus(); });
      stage.appendChild(box);
      // row in the list under the stage
      const row = el("div", "overlay-row");
      it.row = row;
      row.appendChild(el("span", "overlay-row-type", TYPE_LABEL[it.type]));
      const main = el("div", "overlay-row-main");
      if (it.type === "image") {
        main.appendChild(el("span", "overlay-row-name", it.filename || "image"));
      } else if (it.type === "text") {
        const ta = document.createElement("textarea");
        ta.rows = 2; ta.maxLength = 200; ta.value = it.text;
        ta.placeholder = "Text to display";
        ta.addEventListener("input", () => { it.text = ta.value; fit(it); serialize(); });
        it.textEl = ta;
        main.appendChild(ta);
      } else {
        const sel = document.createElement("select");
        fill(sel, dtFormats, (f) => f.id, (f) => f.label);
        sel.value = it.format;
        sel.addEventListener("change", () => { it.format = sel.value; fit(it); serialize(); });
        main.appendChild(sel);
      }
      row.appendChild(main);
      if (it.type !== "image") {
        const color = document.createElement("input");
        color.type = "color"; color.value = it.color; color.title = "Text colour";
        color.addEventListener("input", () => { it.color = color.value; fit(it); serialize(); });
        row.appendChild(color);
      }
      const rm = el("button", "btn btn-xs", "Remove");
      rm.type = "button";
      rm.addEventListener("click", () => removeItem(it));
      row.appendChild(rm);
      row.addEventListener("pointerdown", () => select(it));
      list.appendChild(row);
      items.push(it);
      editor.hidden = false;
      if (it.type === "image" && it.url) {
        box.style.backgroundImage = `url("${it.url}")`;
        const im = new Image();
        im.onload = () => {
          it.aspect = im.width / im.height;
          if (fresh) { it.h = it.w * outputAspect(form) / it.aspect; clamp(it); render(it); serialize(); }
        };
        im.src = it.url;
      }
      syncStage();
      clamp(it); render(it); select(it); serialize();
      return it;
    }
    function freshGeom(type) {
      const base = { image: [0.03, 0.03, 0.22, 0.14], text: [0.35, 0.42, 0.3, 0.1],
                     datetime: [0.03, 0.9, 0.2, 0.07] }[type];
      const off = (items.length % 6) * 0.03;
      return { x: base[0] + off, y: base[1] + (type === "datetime" ? -off : off),
               w: base[2], h: base[3] };
    }
    /* ---- toolbar */
    addImg.addEventListener("click", () => {
      const id = uid();
      const input = document.createElement("input");
      input.type = "file";
      input.accept = "image/png,image/jpeg,image/webp,image/bmp";
      input.name = "overlay_file_" + id;            // the server looks the file up by item id
      filesHost.appendChild(input);
      input.addEventListener("change", () => {
        const f = input.files && input.files[0];
        if (!f) { input.remove(); return; }
        addItem(Object.assign({ id, type: "image", filename: f.name,
                                url: URL.createObjectURL(f), fileInput: input },
                              freshGeom("image")), true);
      });
      input.addEventListener("cancel", () => input.remove());
      input.click();
    });
    addTxt.addEventListener("click", () => {
      const it = addItem(Object.assign({ type: "text", text: "Text" }, freshGeom("text")), true);
      if (it.textEl) { it.textEl.focus(); it.textEl.select(); }
    });
    dtFormats.forEach((f) => {
      const b = el("button", "btn btn-xs", f.label);
      b.type = "button";
      b.title = "e.g. " + formatSample(f.strftime);
      b.addEventListener("click", () => {
        fmtBar.hidden = true;
        addItem(Object.assign({ type: "datetime", format: f.id }, freshGeom("datetime")), true);
      });
      fmtBar.appendChild(b);
    });
    addDt.addEventListener("click", () => { fmtBar.hidden = !fmtBar.hidden; });
    if (textInfo.available === false) {
      addTxt.disabled = addDt.disabled = true;
      note.hidden = false;
      note.textContent = "Text and date/time overlays are unavailable: " +
        (textInfo.reason || "drawtext is missing") + ".";
    }
    window.addEventListener("resize", () => items.forEach(fit));
    jsonInput.value = "[]";
    syncStage();
    const ctl = {
      syncStage,
      loadExisting(overlays) {
        (overlays || []).forEach((ov) => addItem({
          id: ov.id, type: ov.type, x: +ov.x, y: +ov.y, w: +ov.w, h: +ov.h,
          text: ov.text, color: ov.color, format: ov.format, filename: ov.filename,
          url: ov.url ? ov.url + "?t=" + Date.now() : null,
        }, false));
        if (items.length) select(items[items.length - 1]);
      },
    };
    form._overlay = ctl;
    return ctl;
  }
  /* --------------------------------------------------------- output summary */
  function outputSummary(opt, interpolated) {
    if (opt.image_format) {
      const p = ["Image", opt.image_format.toUpperCase()];
      if (opt.super_resolution) p.push("SR " + opt.sr_scale + "x");
      else if (opt.resolution === "custom" && opt.custom_width) p.push(opt.custom_width + "x" + opt.custom_height);
      else if (opt.resolution && opt.resolution !== "original") p.push(opt.resolution);
      return p.join(" \u00b7 ");
    }
    const a = opt.audio || "aac";
    const ch = (opt.audio_channels && opt.audio_channels !== "stereo"
                && a !== "none" && a !== "copy")
      ? " " + (AUDIO_CHANNEL_LABELS[opt.audio_channels] || opt.audio_channels) : "";
    const audioLabel = a === "none" ? null
      : (a === "copy" ? "audio copy" : a.toUpperCase() + ch + " audio");
    if (opt.codec === "none") return "Audio only \u00b7 " + (audioLabel || "no audio");
    if (opt.codec === "copy") return ["Copy (passthrough)", audioLabel].filter(Boolean).join(" \u00b7 ");
    const parts = [opt.codec === "auto" ? "Auto" : opt.codec.toUpperCase()];
    if (opt.accel && opt.accel !== "software") parts.push(opt.accel);
    if (opt.resolution === "custom" && opt.custom_width) parts.push(opt.custom_width + "x" + opt.custom_height);
    else if (opt.resolution && opt.resolution !== "original") parts.push(opt.resolution);
    if (opt.super_resolution) parts.push("SR " + opt.sr_scale + "x");
    if (opt.framerate) parts.push(opt.framerate + "fps" + (interpolated ? " (i)" : ""));
    if (opt.bitrate) parts.push(opt.bitrate + "bps");
    if (audioLabel) parts.push(audioLabel);
    return parts.join(" \u00b7 ");
  }
  /* ------------------------------------------------------- browser playback */
  const ICONS = {
    play: '<svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>',
    pause: '<svg viewBox="0 0 24 24"><path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>',
    unmuted: '<svg viewBox="0 0 24 24"><path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3A4.5 4.5 0 0 0 14 7.97v8.05c1.48-.73 2.5-2.25 2.5-4.02zM14 3.23v2.06c2.89.86 5 3.54 5 6.71s-2.11 5.85-5 6.71v2.06c4.01-.91 7-4.49 7-8.77s-2.99-7.86-7-8.77z"/></svg>',
    muted: '<svg viewBox="0 0 24 24"><path d="M16.5 12A4.5 4.5 0 0 0 14 7.97v2.21l2.45 2.45c.03-.2.05-.41.05-.63zm2.5 0c0 .94-.2 1.82-.54 2.64l1.51 1.51A8.8 8.8 0 0 0 21 12c0-4.28-2.99-7.86-7-8.77v2.06c2.89.86 5 3.54 5 6.71zM4.27 3 3 4.27 7.73 9H3v6h4l5 5v-6.73l4.25 4.25c-.67.52-1.42.93-2.25 1.18v2.06a9 9 0 0 0 3.69-1.81L19.73 21 21 19.73l-9-9L4.27 3zM12 4 9.91 6.09 12 8.18V4z"/></svg>',
    fullscreen: '<svg viewBox="0 0 24 24"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg>',
    exitFullscreen: '<svg viewBox="0 0 24 24"><path d="M5 16h3v3h2v-5H5v2zm3-8H5v2h5V5H8v3zm6 11h2v-3h3v-2h-5v5zm2-11V5h-2v5h5V8h-3z"/></svg>',
    close: '<svg viewBox="0 0 24 24"><path d="M19 6.41 17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>',
  };
  const CONTAINER_MIME = { mp4: "video/mp4", webm: "video/webm", mkv: "video/x-matroska", ts: "video/mp2t" };
  const CODEC_STRINGS = {
    h264: ["avc1.640028"],
    hevc: ["hvc1.1.6.L123.B0", "hev1.1.6.L123.B0"],
    av1: ["av01.0.08M.08"],
    vp9: ["vp09.00.31.08"],
    vp8: ["vp8"],
  };
  /** "probably" | "maybe" | "" – can this browser play a finished job natively? */
  function browserSupport(job) {
    const mime = CONTAINER_MIME[job.container];
    const v = document.createElement("video");
    if (!mime || !v.canPlayType) return "";
    const codecs = CODEC_STRINGS[(job.options || {}).codec];
    if (!codecs) return v.canPlayType(mime);            // passthrough: codec unknown
    let best = "";
    codecs.forEach((c) => {
      const r = v.canPlayType(mime + '; codecs="' + c + '"');
      if (r === "probably" || (r && !best)) best = r;
    });
    return best;
  }
  function fmtTime(s) {
    if (!isFinite(s) || s < 0) s = 0;
    s = Math.floor(s);
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    const ms = (h ? String(m).padStart(2, "0") : m) + ":" + String(sec).padStart(2, "0");
    return h ? h + ":" + ms : ms;
  }
  const fullscreenElement = () => document.fullscreenElement || document.webkitFullscreenElement || null;
  function exitFullscreen() {
    const fn = document.exitFullscreen || document.webkitExitFullscreen;
    if (!fn) return;
    const p = fn.call(document);
    if (p && p.catch) p.catch(() => {});
  }
  function tryPlay(video) {
    const p = video.play();
    // autoplay policy fallback: start muted, the user can unmute
    if (p && p.catch) p.catch(() => { video.muted = true; video.play().catch(() => {}); });
  }
  function iconBtn(icon, title, cls) {
    const b = el("button", "pl-btn" + (cls ? " " + cls : ""));
    b.type = "button";
    b.innerHTML = ICONS[icon];
    b.title = title;
    b.setAttribute("aria-label", title);
    return b;
  }
  function setIcon(btn, icon, title) {
    btn.innerHTML = ICONS[icon];
    btn.title = title;
    btn.setAttribute("aria-label", title);
  }
  /** Minimal custom video player: play/pause, (seekbar), mute, fullscreen, optional close. */
  function createPlayer({ live = false, onClose = null } = {}) {
    const root = el("div", "player" + (live ? " player-live" : ""));
    const video = el("video", "player-video");
    video.setAttribute("playsinline", "");
    video.preload = "auto";
    const msg = el("div", "player-msg");
    msg.hidden = true;
    const bar = el("div", "player-bar");
    const playBtn = iconBtn("play", "Play");
    bar.appendChild(playBtn);
    let seek = null, timeEl = null, scrubbing = false;
    if (live) {
      bar.appendChild(el("span", "pl-live", "LIVE"));
      bar.appendChild(el("span", "pl-spacer"));
    } else {
      seek = el("input", "pl-seek");
      seek.type = "range"; seek.min = "0"; seek.max = "1000"; seek.step = "1"; seek.value = "0";
      seek.setAttribute("aria-label", "Seek");
      timeEl = el("span", "pl-time", "0:00 / 0:00");
      bar.appendChild(seek);
      bar.appendChild(timeEl);
    }
    const muteBtn = iconBtn("unmuted", "Mute");
    const fsBtn = iconBtn("fullscreen", "Fullscreen");
    bar.appendChild(muteBtn);
    bar.appendChild(fsBtn);
    root.appendChild(video);
    root.appendChild(msg);
    root.appendChild(bar);
    if (onClose) {
      const closeBtn = iconBtn("close", "Close preview", "pl-close");
      closeBtn.addEventListener("click", (e) => { e.stopPropagation(); onClose(); });
      root.appendChild(closeBtn);
    }
    const isFs = () => fullscreenElement() === root;
    const togglePlay = () => { if (video.paused) tryPlay(video); else video.pause(); };
    function toggleFullscreen() {
      if (isFs()) exitFullscreen();
      else if (root.requestFullscreen) root.requestFullscreen().catch(() => {});
      else if (root.webkitRequestFullscreen) root.webkitRequestFullscreen();
      else if (video.webkitEnterFullscreen) video.webkitEnterFullscreen();   // iOS Safari
    }
    const onFsChange = () => setIcon(fsBtn, isFs() ? "exitFullscreen" : "fullscreen",
                                     isFs() ? "Exit fullscreen" : "Fullscreen");
    let idleTimer = null;
    const wake = () => {                       // auto-hide controls while playing
      root.classList.remove("idle");
      clearTimeout(idleTimer);
      idleTimer = setTimeout(() => { if (!video.paused) root.classList.add("idle"); }, 2500);
    };
    playBtn.addEventListener("click", togglePlay);
    video.addEventListener("click", togglePlay);
    video.addEventListener("dblclick", toggleFullscreen);
    video.addEventListener("play", () => { setIcon(playBtn, "pause", "Pause"); wake(); });
    video.addEventListener("pause", () => { setIcon(playBtn, "play", "Play"); wake(); });
    video.addEventListener("ended", () => setIcon(playBtn, "play", "Play"));
    muteBtn.addEventListener("click", () => { video.muted = !video.muted; });
    video.addEventListener("volumechange", () => {
      const off = video.muted || video.volume === 0;
      setIcon(muteBtn, off ? "muted" : "unmuted", off ? "Unmute" : "Mute");
    });
    fsBtn.addEventListener("click", toggleFullscreen);
    document.addEventListener("fullscreenchange", onFsChange);
    document.addEventListener("webkitfullscreenchange", onFsChange);
    root.addEventListener("pointermove", wake);
    root.addEventListener("pointerdown", wake);
    if (seek) {
      const dur = () => (isFinite(video.duration) && video.duration > 0 ? video.duration : 0);
      const showTime = (t) => { timeEl.textContent = fmtTime(t) + " / " + fmtTime(dur()); };
      video.addEventListener("timeupdate", () => {
        if (scrubbing) return;
        if (dur()) seek.value = String(Math.round(video.currentTime / dur() * 1000));
        showTime(video.currentTime);
      });
      video.addEventListener("durationchange", () => showTime(video.currentTime));
      seek.addEventListener("input", () => { scrubbing = true; showTime(seek.value / 1000 * dur()); });
      seek.addEventListener("change", () => {
        if (dur()) video.currentTime = seek.value / 1000 * dur();
        scrubbing = false;
      });
    }
    function setMessage(text) { msg.textContent = text || ""; msg.hidden = !text; }
    function destroy() {
      clearTimeout(idleTimer);
      document.removeEventListener("fullscreenchange", onFsChange);
      document.removeEventListener("webkitfullscreenchange", onFsChange);
      if (isFs()) exitFullscreen();
      try { video.pause(); } catch (_) {}
      video.removeAttribute("src");
      video.load();
      root.remove();
    }
    return { root, video, setMessage, destroy };
  }
  /* ------------------------------------------- static video: modal player */
  function ensurePlayerModal() {
    let modal = document.getElementById("player-modal");
    if (modal) return modal;
    modal = el("div", "modal player-modal");
    modal.id = "player-modal";
    const box = el("div", "modal-box player-modal-box");
    const head = el("div", "modal-head");
    head.appendChild(el("span", "player-title", "Video"));
    const closeBtn = el("button", "modal-close");
    closeBtn.type = "button";
    closeBtn.innerHTML = "&#10005;";
    head.appendChild(closeBtn);
    box.appendChild(head);
    box.appendChild(el("div", "player-modal-body"));
    modal.appendChild(box);
    document.body.appendChild(modal);
    closeBtn.addEventListener("click", closeVideoModal);
    modal.addEventListener("click", (e) => { if (e.target === modal) closeVideoModal(); });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && modal.classList.contains("show") && !fullscreenElement()) closeVideoModal();
    });
    return modal;
  }
  function openVideoModal(job) {
    const modal = ensurePlayerModal();
    closeVideoModal();
    modal.querySelector(".player-title").textContent = job.name + " \u2014 " + job.container.toUpperCase();
    modalPlayer = createPlayer({ live: false });
    modal.querySelector(".player-modal-body").appendChild(modalPlayer.root);
    const { video } = modalPlayer;
    video.addEventListener("error", () => {
      if (!modalPlayer || modalPlayer.video !== video) return;
      const codec = ((job.options || {}).codec || "?").toUpperCase();
      modalPlayer.setMessage(`This browser cannot play this file (${job.container.toUpperCase()} / ${codec}). Use Download instead.`);
    });
    video.src = "/api/jobs/" + job.id + "/play";
    modal.classList.add("show");
    tryPlay(video);
  }
  function openImageModal(job) {
    const modal = ensurePlayerModal();
    closeVideoModal();
    modal.querySelector(".player-title").textContent = job.name + " \u2014 " + job.container.toUpperCase();
    const img = el("img", "player-modal-img");
    img.alt = job.name;
    img.src = "/api/jobs/" + job.id + "/play?t=" + Date.now();
    modal.querySelector(".player-modal-body").appendChild(img);
    modal.classList.add("show");
  }
  function closeVideoModal() {
    const modal = document.getElementById("player-modal");
    if (modal) {
      modal.classList.remove("show");
      modal.querySelectorAll(".player-modal-img").forEach((i) => i.remove());
    }
    if (modalPlayer) { modalPlayer.destroy(); modalPlayer = null; }
  }
  /* ------------------------------------------- live video: HLS / DASH engine */
  const scriptPromises = {};
  function loadScript(src) {
    if (!scriptPromises[src]) {
      scriptPromises[src] = new Promise((resolve, reject) => {
        const s = document.createElement("script");
        s.src = src;
        s.async = true;
        s.onload = () => resolve();
        s.onerror = () => { delete scriptPromises[src]; reject(new Error("could not load " + src)); };
        document.head.appendChild(s);
      });
    }
    return scriptPromises[src];
  }
  async function attachLiveSource(player, stream, state) {
    const { video, setMessage } = player;
    const url = stream.playback_url;
    const retry = (fn, delay = 2000) => {
      if (state.closed) return;
      clearTimeout(state.timer);
      state.timer = setTimeout(() => { if (!state.closed) fn(); }, delay);
    };
    if (stream.output_format === "hls") {
      if (video.canPlayType("application/vnd.apple.mpegurl")) {       // native HLS (Safari)
        video.addEventListener("error", () => {
          if (state.closed) return;
          if (state.retries++ >= 20) { setMessage("Playback failed"); return; }
          setMessage("Waiting for stream\u2026");
          retry(() => { video.src = url; tryPlay(video); });
        });
        video.addEventListener("playing", () => setMessage(""));
        setMessage("Connecting\u2026");
        video.src = url;
        tryPlay(video);
        return;
      }
      setMessage("Loading player\u2026");
      await loadScript(HLS_JS);
      if (state.closed) return;
      const Hls = window.Hls;
      if (!Hls || !Hls.isSupported()) { setMessage("HLS playback is not supported by this browser"); return; }
      const hls = new Hls({ enableWorker: true, backBufferLength: 30, liveDurationInfinity: true });
      state.engine = hls;
      hls.on(Hls.Events.ERROR, (_evt, data) => {
        if (!data.fatal || state.closed) return;
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR && state.retries++ < 20) {
          setMessage("Waiting for stream\u2026");      // playlist/segments not there (yet)
          retry(() => hls.startLoad());
        } else if (data.type === Hls.ErrorTypes.MEDIA_ERROR && state.retries++ < 20) {
          hls.recoverMediaError();
        } else {
          setMessage("Playback failed (" + (data.details || data.type) + ")");
        }
      });
      hls.on(Hls.Events.MANIFEST_PARSED, () => { state.retries = 0; tryPlay(video); });
      hls.on(Hls.Events.FRAG_BUFFERED, () => setMessage(""));
      hls.attachMedia(video);
      hls.loadSource(url);
      setMessage("Connecting\u2026");
      return;
    }
    if (stream.output_format === "dash") {
      setMessage("Loading player\u2026");
      await loadScript(DASH_JS);
      if (state.closed) return;
      const dashjs = window.dashjs;
      if (!dashjs) { setMessage("DASH playback is not supported by this browser"); return; }
      const dash = dashjs.MediaPlayer().create();
      state.engine = dash;
      dash.updateSettings({
        streaming: {
          retryAttempts: { MPD: 30, MediaSegment: 10, InitializationSegment: 10 },
          retryIntervals: { MPD: 2000, MediaSegment: 1000, InitializationSegment: 1000 },
        },
      });
      const ev = dashjs.MediaPlayer.events;
      dash.on(ev.ERROR, (e) => {
        if (state.closed) return;
        const err = e.error || {};
        setMessage("Playback failed (" + (err.message || err.code || "unknown error") + ")");
      });
      dash.on(ev.CAN_PLAY, () => tryPlay(video));
      dash.on(ev.PLAYBACK_PLAYING, () => setMessage(""));
      dash.initialize(video, url, false);
      setMessage("Connecting\u2026");
      return;
    }
    setMessage("This output format cannot be played in the browser");
  }
  function destroyLiveSource(state) {
    if (!state) return;
    state.closed = true;
    clearTimeout(state.timer);
    const eng = state.engine;
    state.engine = null;
    if (!eng) return;
    try {
      if (typeof eng.destroy === "function") eng.destroy();
      else if (typeof eng.reset === "function") eng.reset();
    } catch (_) {}
  }
  async function openLivePreview(detail, stream) {
    closeLivePreview(detail, false);
    const ui = detail._ui;
    const player = createPlayer({ live: true, onClose: () => closeLivePreview(detail, true) });
    const state = { engine: null, retries: 0, timer: null, closed: false };
    detail._live = { player, state };
    ui.thumbWrap.classList.add("has-player");
    ui.thumbWrap.appendChild(player.root);
    try {
      await attachLiveSource(player, stream, state);
    } catch (err) {
      if (!state.closed) player.setMessage("Could not load the playback library (" + err.message + ")");
    }
  }
  function closeLivePreview(detail, refreshThumb) {
    const live = detail._live;
    if (!live) return;
    detail._live = null;
    destroyLiveSource(live.state);
    live.player.destroy();
    detail._ui.thumbWrap.classList.remove("has-player");
    if (refreshThumb && !detail.hidden) loadThumb(detail._ui.sid, detail._ui.img, detail._ui.msg);
  }
  /* -------------------------------------------------------------- dashboard */
  function initDashboard() {
    setupTabs();
    ensureRowMenu();
    ensurePlayerModal();
    initMonitor();
    const modal = document.getElementById("log-modal");
    modal.querySelector(".modal-close").onclick = () => modal.classList.remove("show");
    modal.addEventListener("click", (e) => { if (e.target === modal) modal.classList.remove("show"); });
    document.addEventListener("click", closeAllMenus);
    window.addEventListener("scroll", closeAllMenus, true);
    window.addEventListener("resize", closeAllMenus);
    refreshAll();
    setInterval(refreshAll, 2500);
  }
  function setupTabs() {
    const params = new URLSearchParams(location.search);
    const valid = ["live", "static", "map"];
    const requested = params.get("tab");
    const active = valid.includes(requested) ? requested : "live";
    document.querySelectorAll(".tab").forEach((t) =>
      t.addEventListener("click", () => selectTab(t.dataset.tab)));
    selectTab(active);
  }
  function selectTab(name) {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    document.getElementById("tab-" + name).classList.add("active");
    history.replaceState(null, "", "?tab=" + name);
    if (name === "map") showMapTab();
    else closeMapPopups();
  }
  async function refreshAll() {
    try {
      const [streams, jobs] = await Promise.all([api("/api/streams"), api("/api/jobs")]);
      renderStreams(streams);
      renderJobs(jobs);
      refreshMap(streams);
    } catch (_) {}
  }
  /* ------------------------------------------------------ floating row menu */
  function ensureRowMenu() {
    if (document.getElementById("row-menu")) return;
    const m = el("div", "menu-list");
    m.id = "row-menu";
    m.hidden = true;
    m.addEventListener("click", (e) => e.stopPropagation());
    document.body.appendChild(m);
  }
  function closeAllMenus() {
    const m = document.getElementById("row-menu");
    if (m) { m.hidden = true; m.innerHTML = ""; }
    openMenuKey = null;
  }
  function menuAdd(mlist, label, cls, handler, disabled) {
    const b = el("button", cls || "", label);
    b.type = "button";
    b.disabled = !!disabled;
    if (!disabled) b.addEventListener("click", () => { closeAllMenus(); handler(); });
    mlist.appendChild(b);
    return b;
  }
  function menuLink(mlist, label, href) {
    const a = el("a", "", label);
    a.href = href;
    a.addEventListener("click", closeAllMenus);
    mlist.appendChild(a);
    return a;
  }
  function buildStreamMenu(mlist, s) {
    mlist.innerHTML = "";
    if (s.status === "running") menuAdd(mlist, "Stop", "", () => doAction("/api/streams/" + s.id + "/stop"));
    else menuAdd(mlist, "Start", "", () => doAction("/api/streams/" + s.id + "/start"));
    if (s.playback_url) {
      menuAdd(mlist, "Copy playback URL", "", () => {
        navigator.clipboard.writeText(s.playback_url).then(() => toast("Playback link copied"));
      });
    }
    if (s.kind !== "mosaic") {
      menuLink(mlist, "Edit configuration", "/streams/" + s.id + "/edit");
    }
    menuAdd(mlist, "View log", "", () => showLog("/api/streams/" + s.id + "/log", s.name));
    mlist.appendChild(el("div", "sep"));
    menuAdd(mlist, "Delete stream", "danger", () => confirmDelete("/api/streams/" + s.id, "stream"));
  }
  function buildJobMenu(mlist, j) {
    mlist.innerHTML = "";
    const active = j.status === "queued" || j.status === "running";
    if (j.status === "completed") {
      if (j.media_type === "image") {
        const viewable = IMAGE_VIEWABLE.includes(j.container);
        menuAdd(mlist,
                "View image" + (viewable ? "" : " \u2014 not supported by this browser"),
                "", () => openImageModal(j), !viewable);
      } else {
        const support = browserSupport(j);
        menuAdd(mlist,
                "Play in browser" + (support ? "" : " \u2014 not supported by this browser"),
                "", () => openVideoModal(j), !support);
      }
      menuLink(mlist, "Download", "/api/jobs/" + j.id + "/download");
    }
    if (j.live_capture && j.status === "running") {
      menuAdd(mlist, "Stop recording (keep file)", "",
              () => doAction("/api/jobs/" + j.id + "/stop"));
    }
    if (active) {
      menuAdd(mlist, j.live_capture ? "Cancel (discard recording)" : "Cancel",
              "", () => doAction("/api/jobs/" + j.id + "/cancel"));
    }
    menuAdd(mlist, "View log", "", () => showLog("/api/jobs/" + j.id + "/log", j.name));
    if (!active) {
      mlist.appendChild(el("div", "sep"));
      menuAdd(mlist, "Remove job", "danger",
              () => confirmDelete("/api/jobs/" + j.id, "job and its output file"));
    }
  }
  function openRowMenu(toggle, key, build) {
    const m = document.getElementById("row-menu");
    if (openMenuKey === key && !m.hidden) { closeAllMenus(); return; }
    build(m);
    m.hidden = false;
    const r = toggle.getBoundingClientRect();
    m.style.left = "auto";
    m.style.right = Math.max(8, window.innerWidth - r.right) + "px";
    m.style.top = (r.bottom + 4) + "px";
    const mh = m.offsetHeight;
    if (r.bottom + 4 + mh > window.innerHeight - 8) {
      m.style.top = Math.max(8, r.top - 4 - mh) + "px";
    }
    openMenuKey = key;
  }
  function menuToggle(key, build) {
    const toggle = el("button", "btn btn-xs menu-toggle", "Actions \u25be");
    toggle.type = "button";
    toggle.addEventListener("click", (e) => { e.stopPropagation(); openRowMenu(toggle, key, build); });
    return toggle;
  }
  /* ---------------------------------------------------------- streams table */
  function loadThumb(sid, img, msg) {
    const probe = new Image();
    probe.onload = () => { img.src = probe.src; img.hidden = false; msg.hidden = true; };
    probe.onerror = () => {
      msg.hidden = false;
      msg.textContent = "No preview available";
      if (!img.src) img.hidden = true;
    };
    probe.src = "/api/streams/" + sid + "/thumbnail?t=" + Date.now();
  }
  const INFO_REFRESH_MS = 3000;
  const THUMB_REFRESH_MS = 30000;
  function renderMediaInfo(infoEl, data) {
    infoEl.innerHTML = "";
    const line = (label, pair) => {
      const d = el("div", "info-line");
      d.appendChild(el("span", "info-label", label));
      const io = el("span", "info-io");
      io.appendChild(el("span", "io-in", (pair && pair.input) || "unknown"));
      io.appendChild(el("span", "io-arrow", "\u2192"));
      io.appendChild(el("span", "io-out", (pair && pair.output) || "-"));
      d.appendChild(io);
      return d;
    };
    infoEl.appendChild(line("Resolution", data.resolution));
    infoEl.appendChild(line("Bitrate", data.bitrate));
    infoEl.appendChild(line("Framerate", data.framerate));
    infoEl.appendChild(line("Video codec", data.codec));
    if (data.audio_codec) infoEl.appendChild(line("Audio codec", data.audio_codec));
    if (data.note) infoEl.appendChild(el("div", "info-note", data.note));
  }
  async function loadMediaInfo(detail, sid, infoEl) {
    if (detail._infoBusy) return;
    detail._infoBusy = true;
    try {
      const data = await api("/api/streams/" + sid + "/mediainfo");
      if (!detail.hidden) renderMediaInfo(infoEl, data);
    } catch (_) {
      if (!infoEl.querySelector(".info-line")) {
        infoEl.innerHTML = '<div class="info-empty">Stream info unavailable</div>';
      }
    } finally {
      detail._infoBusy = false;
    }
  }
  function stopDetail(detail) {
    if (detail._timer) { clearInterval(detail._timer); detail._timer = null; }
    if (detail._infoTimer) { clearInterval(detail._infoTimer); detail._infoTimer = null; }
    closeLivePreview(detail, false);
  }
  function startDetail(detail) {
    stopDetail(detail);
    const { sid, img, msg, info } = detail._ui;
    loadThumb(sid, img, msg);
    loadMediaInfo(detail, sid, info);
    detail._timer = setInterval(() => {
      // no thumbnail refreshes (= extra ffmpeg runs) while the live preview is playing
      if (!document.hidden && !detail._live) loadThumb(sid, img, msg);
    }, THUMB_REFRESH_MS);
    detail._infoTimer = setInterval(() => {
      if (!document.hidden) loadMediaInfo(detail, sid, info);
    }, INFO_REFRESH_MS);
  }
  const streamWatchable = (s) =>
    s.status === "running" && !!s.playback_url && (s.output_format === "hls" || s.output_format === "dash");
  function createStreamRow(s) {
    const row = el("tr", "stream-row");
    row.dataset.sid = s.id;
    row._stream = s;
    row.appendChild(el("td", "cell-trunc"));                 // name
    row.appendChild(el("td", "cell-mono cell-trunc cell-url")); // input url
    row.appendChild(el("td", "cell-trunc"));                 // output
    row.appendChild(el("td"));                               // status
    const actionsTd = el("td", "actions-cell");
    actionsTd.appendChild(menuToggle("stream:" + s.id, (m) => buildStreamMenu(m, row._stream || s)));
    row.appendChild(actionsTd);
    const expandTd = el("td", "expand-cell");
    const expandBtn = el("button", "expand-btn", "\u25b8");
    expandBtn.type = "button";
    expandBtn.setAttribute("aria-expanded", "false");
    expandTd.appendChild(expandBtn);
    row.appendChild(expandTd);
    const detail = el("tr", "stream-detail");
    detail.dataset.sid = s.id;
    detail.hidden = true;
    const dtd = el("td");
    dtd.colSpan = 6;
    const boxWrap = el("div", "detail-box");
    const thumbWrap = el("div", "thumb-wrap");
    const img = el("img", "stream-thumb");
    img.alt = "";
    img.hidden = true;
    const msg = el("div", "thumb-msg", "Loading preview\u2026");
    const playBtn = el("button", "thumb-play");
    playBtn.type = "button";
    playBtn.title = "Watch the output in the browser";
    playBtn.setAttribute("aria-label", playBtn.title);
    playBtn.innerHTML = ICONS.play;
    playBtn.hidden = true;
    playBtn.addEventListener("click", () => openLivePreview(detail, row._stream || s));
    thumbWrap.appendChild(img);
    thumbWrap.appendChild(msg);
    thumbWrap.appendChild(playBtn);
    const info = el("div", "detail-info");
    info.innerHTML = '<div class="info-empty">Loading stream info\u2026</div>';
    const meta = el("div", "detail-meta");
    boxWrap.appendChild(thumbWrap);
    boxWrap.appendChild(info);
    boxWrap.appendChild(meta);
    dtd.appendChild(boxWrap);
    detail.appendChild(dtd);
    detail._ui = { sid: s.id, thumbWrap, img, msg, playBtn, info };
    expandBtn.addEventListener("click", () => {
      const open = detail.hidden;
      expandBtn.setAttribute("aria-expanded", String(open));
      detail.hidden = !open;
      if (open) startDetail(detail);
      else stopDetail(detail);
    });
    return { row, detail };
  }
  function updateStreamRow(row, detail, s) {
    row._stream = s;
    const title = (s.yt && s.yt.title) || "";
    const isMosaic = s.kind === "mosaic";
    row.children[0].textContent = (s.source_kind === "youtube" ? "\u25b6 " : "") + s.name;
    row.children[0].title = s.name + (title ? "\n" + title : "");
    row.children[1].innerHTML = "";
    if (isMosaic) {
      const n = (s.inputs || []).length;
      row.children[1].className = "cell-trunc";
      row.children[1].textContent = "Mosaic \u2014 " + s.grid_cols + "\u00d7" + s.grid_rows
        + ", " + n + " input" + (n === 1 ? "" : "s");
      row.children[1].title = (s.inputs || []).join("\n");
    } else {
      row.children[1].className = "cell-mono cell-trunc cell-url";
      const bdi = el("bdi", null, s.input_url || "");
      row.children[1].appendChild(bdi);
      row.children[1].title = s.input_url || "";
    }
    let out = outputSummary(s.options, s.interpolated) + " \u00b7 " + s.output_format.toUpperCase();
    if (isMosaic) out = "Mosaic \u00b7 " + out;
    if ((s.overlays || []).length) out += " \u00b7 overlay";
    row.children[2].textContent = out;
    row.children[2].title = out;
    row.children[3].innerHTML = "";
    row.children[3].appendChild(el("span", "badge badge-" + s.status, s.status));
    const meta = detail.querySelector(".detail-meta");
    meta.innerHTML = "";
    const metaLine = (label, value, mono) => {
      const d = el("div", "meta-full");
      d.appendChild(el("strong", null, label + ": "));
      d.appendChild(mono ? el("code", null, value) : document.createTextNode(String(value)));
      return d;
    };
    meta.appendChild(metaLine("Status", s.status));
    meta.appendChild(metaLine("Name", s.name));
    if (s.yt) meta.appendChild(metaLine("YouTube title", s.yt.title + (s.yt.is_live ? " (live)" : " (VOD)")));
    if (isMosaic) {
      (s.inputs || []).forEach((u, i) => meta.appendChild(metaLine("Input " + (i + 1), u, true)));
    } else {
      meta.appendChild(metaLine("Source URL", s.input_url, true));
    }
    if (s.playback_url) meta.appendChild(metaLine("Playback URL", s.playback_url, true));
    if (s.last_exit != null) meta.appendChild(metaLine("Last exit code", s.last_exit));
    const watchable = streamWatchable(s);
    detail._ui.playBtn.hidden = !watchable;
    if (!watchable && detail._live) closeLivePreview(detail, true);
  }
  function renderStreams(list) {
    const body = document.getElementById("streams-body");
    if (body.querySelector("td.empty")) body.innerHTML = "";
    const seen = new Set();
    let anchor = null;
    list.forEach((s) => {
      seen.add(s.id);
      let row = body.querySelector('tr.stream-row[data-sid="' + s.id + '"]');
      let detail = body.querySelector('tr.stream-detail[data-sid="' + s.id + '"]');
      if (!row) ({ row, detail } = createStreamRow(s));
      updateStreamRow(row, detail, s);
      // only move nodes when the order actually changed (keeps a playing <video> untouched)
      const expected = anchor ? anchor.nextSibling : body.firstChild;
      if (expected !== row) body.insertBefore(row, expected);
      if (row.nextSibling !== detail) body.insertBefore(detail, row.nextSibling);
      anchor = detail;
    });
    body.querySelectorAll("tr.stream-row").forEach((r) => {
      if (seen.has(r.dataset.sid)) return;
      const d = body.querySelector('tr.stream-detail[data-sid="' + r.dataset.sid + '"]');
      if (d) { stopDetail(d); d.remove(); }
      r.remove();
      if (openMenuKey === "stream:" + r.dataset.sid) closeAllMenus();
    });
    if (!list.length) {
      const tr = el("tr");
      const td = el("td", "empty", "No live streams yet.");
      td.colSpan = 6;
      tr.appendChild(td);
      body.appendChild(tr);
    }
  }
  /* ------------------------------------------------------------- jobs table */
  function emptyRow(cols, text) {
    const tr = el("tr");
    const td = el("td", "empty", text);
    td.colSpan = cols;
    tr.appendChild(td);
    return tr;
  }
  function badgeCell(status, title) {
    const td = el("td");
    td.appendChild(el("span", "badge badge-" + status, status));
    if (title) td.title = title;
    return td;
  }
  function renderJobs(list) {
    const body = document.getElementById("jobs-body");
    body.innerHTML = "";
    if (openMenuKey && openMenuKey.startsWith("job:") &&
        !list.some((j) => "job:" + j.id === openMenuKey)) closeAllMenus();
    if (!list.length) { body.appendChild(emptyRow(6, "No video jobs yet.")); return; }
    list.forEach((j) => {
      const tr = el("tr");
      const nameTd = el("td", "cell-trunc", j.name);
      nameTd.title = j.name;
      tr.appendChild(nameTd);
      const src = el("td", "cell-mono cell-trunc" +
                     (j.source.type === "youtube" ? "" : " cell-url"));
      src.appendChild(el("bdi", null, (SRC_ICON[j.source.type] || "") + j.source.name));
      src.title = j.source.name;
      tr.appendChild(src);
      let outText = outputSummary(j.options, j.interpolated);
      if (j.media_type !== "image") outText += " \u00b7 " + j.container.toUpperCase();
      if (j.slide_seconds) outText += " \u00b7 " + j.slide_seconds + "s/slide";
      const outTd = el("td", "cell-trunc", outText);
      outTd.title = outTd.textContent + (j.interpolated ? " (motion interpolated)" : "");
      tr.appendChild(outTd);
      if (j.interpolated) tr.lastChild.title = "Frame rate raised with motion interpolation (minterpolate)";
      const pct = j.status === "completed" ? 100 : (j.progress || 0);
      const pc = el("td");
      const wrap = el("div", "progress");
      const bar = el("div", "progress-bar");
      bar.style.width = pct + "%";
      wrap.appendChild(bar);
      pc.appendChild(wrap);
      let label = (j.live_capture && j.status === "running") ? "\u2014" : pct.toFixed(0) + "%";
      if (j.status === "running" && j.phase) label += " " + (PHASE_LABEL[j.phase] || j.phase);
      if (j.status === "running" && j.speed) label += " (" + j.speed + ")";
      pc.appendChild(el("span", "progress-label", label));
      tr.appendChild(pc);
      tr.appendChild(badgeCell(j.status, j.error || ""));
      const ac = el("td", "actions-cell");
      ac.appendChild(menuToggle("job:" + j.id, (m) => buildJobMenu(m, j)));
      tr.appendChild(ac);
      body.appendChild(tr);
    });
  }
  /* --------------------------------------------------------------- actions */
  async function doAction(url) {
    try { await api(url, { method: "POST" }); refreshAll(); }
    catch (e) { toast(e.message, "error"); }
  }
  async function confirmDelete(url, what) {
    if (!confirm("Remove this " + what + "? This cannot be undone.")) return;
    try { await api(url, { method: "DELETE" }); toast("Removed"); refreshAll(); }
    catch (e) { toast(e.message, "error"); }
  }
  async function showLog(url, title) {
    try {
      const text = await (await fetch(url)).text();
      const modal = document.getElementById("log-modal");
      modal.querySelector(".log-title").textContent = "Log \u2014 " + title;
      modal.querySelector("pre").textContent = text;
      modal.classList.add("show");
    } catch (e) { toast(e.message, "error"); }
  }
  /* ------------------------------------------------------------------ forms */
  async function submitForm(form, action, tab) {
    const btn = form.querySelector('button[type="submit"]');
    const errBox = document.getElementById("form-error");
    btn.disabled = true;
    errBox.textContent = "";
    try {
      const res = await action();
      if (res && res.warning) {
        toast(res.warning, "error");
        await new Promise((r) => setTimeout(r, 1600));
      }
      window.location.href = "/?tab=" + tab;
    } catch (err) {
      errBox.textContent = err.message;
      toast(err.message, "error");
      btn.disabled = false;
    }
  }
  async function initStreamForm() {
    const form = document.getElementById("stream-form");
    await setupOptionControls(form);
    setupOverlayEditor(form);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      submitForm(form, () => api("/api/streams", { method: "POST", body: new FormData(form) }), "live");
    });
  }
  async function initMosaicForm() {
    const form = document.getElementById("mosaic-form");
    await setupOptionControls(form);
    setupMosaicInputs(form);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      submitForm(form, () => api("/api/mosaics", { method: "POST", body: new FormData(form) }), "live");
    });
  }
  function setupMosaicInputs(form) {
    const container = form.querySelector("#mosaic-inputs");
    const addBtn = form.querySelector("#mosaic-add-input");
    if (!container) return;
    const wire = (row) => {
      const rm = row.querySelector(".mosaic-remove-input");
      if (rm) rm.addEventListener("click", () => {
        if (container.querySelectorAll(".mosaic-input-row").length > 1) row.remove();
      });
    };
    container.querySelectorAll(".mosaic-input-row").forEach(wire);
    if (addBtn) addBtn.addEventListener("click", () => {
      const row = el("div", "mosaic-input-row");
      const input = el("input", "mosaic-input-url");
      input.name = "inputs";
      input.placeholder = "rtsp://\u2026 | rtmp://\u2026 | https://stream.m3u8";
      const rm = el("button", "btn btn-xs mosaic-remove-input", "Remove");
      rm.type = "button";
      row.appendChild(input);
      row.appendChild(rm);
      container.appendChild(row);
      wire(row);
    });
  }
  
  function prefillStreamForm(form, stream) {
    const f = (n) => form.elements[n];
    const o = stream.options || {};
    f("input_url").value = stream.input_url || "";
    f("name").value = stream.name || "";
    setSelect(f("codec"), o.codec || "h264");
    f("codec").dispatchEvent(new Event("change"));
    if (o.accel) setSelect(f("accel"), o.accel);
    f("accel").dispatchEvent(new Event("change"));
    if (o.resolution === "custom") {
      setSelect(f("resolution"), "custom");
      f("custom_width").value = o.custom_width || "";
      f("custom_height").value = o.custom_height || "";
    } else {
      setSelect(f("resolution"), o.resolution || "original");
    }
    f("resolution").dispatchEvent(new Event("change"));
    if (f("framerate")) f("framerate").value = o.framerate || "";
    if (f("interpolate")) f("interpolate").checked = !!o.interpolate;
    if (f("bitrate")) f("bitrate").value = o.bitrate || "";
    if (f("preset")) setSelect(f("preset"), o.preset || "veryfast");
    setSelect(f("output_format"), stream.output_format || "hls");
    f("output_format").dispatchEvent(new Event("change"));
    if (f("audio_channels")) setSelect(f("audio_channels"), o.audio_channels || "stereo");
    if (f("output_url")) f("output_url").value = stream.output_url || "";
    if (f("audio")) {
      setSelect(f("audio"), o.audio || "aac");
      f("audio").dispatchEvent(new Event("change"));
    }
    if (f("latitude")) f("latitude").value = stream.latitude != null ? stream.latitude : "";
    if (f("longitude")) f("longitude").value = stream.longitude != null ? stream.longitude : "";
  }
  async function initStreamEditForm(sid) {
    const form = document.getElementById("stream-form");
    await setupOptionControls(form);
    const overlay = setupOverlayEditor(form);
    let stream;
    try { stream = await api("/api/streams/" + sid); }
    catch (e) { toast(e.message, "error"); return; }
    prefillStreamForm(form, stream);
    if (overlay) overlay.loadExisting(stream.overlays || []);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      submitForm(form, () => api("/api/streams/" + sid, { method: "PUT", body: new FormData(form) }), "live");
    });
  }
async function initVideoForm() {
    const form = document.getElementById("video-form");
    await setupOptionControls(form);
    const fpsLabel = form.querySelector('[data-role="framerate-label"]');
    const fpsInput = role(form, "framerate");
    const defaultFps = fpsLabel ? fpsLabel.textContent : "Frame rate";
     const fileInput = form.querySelector('input[name="file"]');
    const urlInput = form.querySelector('input[name="input_url"]');
    const submitBtn = form.querySelector('button[type="submit"]');
    const uploadHelp = role(form, "upload-help");
    const IMG_RE = /\.(jpe?g|png|webp|bmp|gif|tiff?)$/i;
    const isImageFile = (f) => (f.type || "").startsWith("image/") || IMG_RE.test(f.name);
    const isImageUrl = (u) => {
      try { return IMG_RE.test(new URL(u.trim()).pathname); } catch (_) { return false; }
    };
    const sync = () => {
      const v = form.querySelector('input[name="source_type"]:checked').value;
      toggleField(form, "file-wrap", v === "upload");
      toggleField(form, "upload-help", v === "upload");
      toggleField(form, "slideshow-wrap", v === "slideshow");
      toggleField(form, "slideshow-help", v === "slideshow");
      toggleField(form, "url-wrap", v === "url");
      toggleField(form, "url-help", v === "url");
      const slideshow = v === "slideshow";
      form.classList.toggle("mode-slideshow", slideshow);
      if (fpsLabel) fpsLabel.textContent = slideshow ? "Seconds per slide" : defaultFps;
      if (fpsInput) {
        fpsInput.placeholder = slideshow ? "5" : "source";
        if (slideshow) fpsInput.removeAttribute("list");
        else fpsInput.setAttribute("list", "fps-list");
      }
      // a single image (upload or URL) switches the output section to image mode
      let image = false;
      if (v === "upload" && fileInput && fileInput.files) {
        image = [...fileInput.files].some(isImageFile);
      } else if (v === "url" && urlInput) {
        image = isImageUrl(urlInput.value);
      }
      form._imageMode = image;
      form.classList.toggle("mode-image", image);
      if (submitBtn) submitBtn.textContent = image ? "Process image" : "Start transcode";
      if (form._updateState) form._updateState();
    };
    form.querySelectorAll('input[name="source_type"]').forEach((r) => r.addEventListener("change", sync));
    if (urlInput) urlInput.addEventListener("input", sync);
    if (fileInput) {
      fileInput.addEventListener("change", () => {
        const files = fileInput.files ? [...fileInput.files] : [];
        const anyImage = files.some(isImageFile);
        if (uploadHelp) {
          uploadHelp.textContent = anyImage && files.length > 1
            ? "An image cannot be combined with other files \u2014 use \u201cImage slideshow\u201d for several images."
            : files.length > 1
              ? files.length + " files will be joined into one video, in the order selected."
              : anyImage ? "Image selected \u2014 the output options below apply to the image."
                         : "Select one file, or several videos to join them into one video.";
        }
        sync();
      });
    }
    sync();
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      submitForm(form, () => api("/api/jobs", { method: "POST", body: new FormData(form) }), "static");
    });
  }
   /* -------------------------------------------------------- monitoring pane */
  let metricCatalog = null;
  const metricCharts = [];
  async function getMetricCatalog() {
    if (!metricCatalog) metricCatalog = await api("/api/metrics/catalog");
    return metricCatalog;
  }
  function labelWrap(text, control) {
    const w = el("label", null, text);
    w.appendChild(control);
    return w;
  }
  function initMonitor() {
    const toggle = document.getElementById("monitor-toggle");
    const pane = document.getElementById("monitor-pane");
    if (!toggle || !pane) return;
    const setOpen = (open) => {
      pane.classList.toggle("open", open);
      try { localStorage.setItem("ffw.monitor.open", open ? "1" : "0"); } catch (_) {}
    };
    toggle.addEventListener("click", () => setOpen(!pane.classList.contains("open")));
    pane.querySelector(".monitor-close").addEventListener("click", () => setOpen(false));
    pane.querySelector('[data-role="add-video-metric"]')
        .addEventListener("click", () => showMetricForm("video"));
    pane.querySelector('[data-role="add-system-metric"]')
        .addEventListener("click", () => showMetricForm("system"));
    let pref = "0";
    try { pref = localStorage.getItem("ffw.monitor.open") || "0"; } catch (_) {}
    if (pref === "1") setOpen(true);
    restoreCharts();
  }
  async function showMetricForm(scope) {
    const host = document.getElementById("monitor-forms");
    host.innerHTML = "";
    let catalog;
    try { catalog = await getMetricCatalog(); }
    catch (e) { toast(e.message, "error"); return; }
    const form = el("div", "metric-form");
    let streamSel = null;
    if (scope === "video") {
      streamSel = el("select");
      let streams = [];
      try { streams = await api("/api/streams"); } catch (_) {}
      if (!streams.length) form.appendChild(el("div", "metric-msg", "No live streams configured yet."));
      fill(streamSel, streams, (s) => s.id, (s) => s.name + " (" + s.status + ")");
      form.appendChild(labelWrap("Stream", streamSel));
    }
    const metricSel = el("select");
    fill(metricSel, catalog[scope], (m) => m.id, (m) => m.label);
    form.appendChild(labelWrap("Metric", metricSel));
    const rangeSel = el("select");
    fill(rangeSel, catalog.ranges, (r) => r.id, (r) => r.label);
    rangeSel.value = "6h";
    form.appendChild(labelWrap("Time range", rangeSel));
    const actions = el("div", "form-actions");
    const addBtn = el("button", "btn btn-primary btn-xs", "Add");
    const cancelBtn = el("button", "btn btn-xs", "Cancel");
    addBtn.type = cancelBtn.type = "button";
    actions.appendChild(addBtn);
    actions.appendChild(cancelBtn);
    form.appendChild(actions);
    host.appendChild(form);
    cancelBtn.addEventListener("click", () => { host.innerHTML = ""; });
    addBtn.addEventListener("click", () => {
      if (scope === "video" && (!streamSel || !streamSel.value)) {
        toast("Select a stream first", "error");
        return;
      }
      const cfg = {
        scope,
        metric: metricSel.value,
        metricLabel: metricSel.options[metricSel.selectedIndex].textContent,
        range: rangeSel.value,
      };
      if (scope === "video") {
        cfg.streams = [{ id: streamSel.value,
                         label: streamSel.options[streamSel.selectedIndex].textContent }];
      }
      host.innerHTML = "";
      addChart(cfg);
      saveCharts();
    });
  }
  async function addChart(cfg) {
    if (cfg.scope === "video" && !Array.isArray(cfg.streams)) {
      cfg.streams = cfg.stream ? [{ id: cfg.stream, label: cfg.streamLabel || cfg.stream }] : [];
    }
    delete cfg.stream;
    delete cfg.streamLabel;
    const host = document.getElementById("monitor-charts");
    const card = el("div", "metric-card");
    const head = el("div", "metric-card-head");
    head.appendChild(el("span", "title",
      cfg.scope === "video" ? cfg.metricLabel : "System \u2014 " + cfg.metricLabel));
    const removeBtn = el("button", "", "\u2715");
    removeBtn.type = "button";
    removeBtn.title = "Remove metric";
    head.appendChild(removeBtn);
    card.appendChild(head);
    const rangeBar = el("div", "metric-range");
    const rangeSel = el("select");
    rangeBar.appendChild(rangeSel);
    card.appendChild(rangeBar);
    const canvasWrap = el("div", "metric-canvas");
    const canvas = el("canvas");
    canvasWrap.appendChild(canvas);
    card.appendChild(canvasWrap);
    const msg = el("div", "metric-msg", "Loading\u2026");
    card.appendChild(msg);
    host.appendChild(card);
    const entry = { cfg, card, canvas, msg, chart: null, timer: null, _newest: 0 };
    metricCharts.push(entry);
    getMetricCatalog().then((c) => {
      fill(rangeSel, c.ranges, (r) => r.id, (r) => r.label);
      rangeSel.value = cfg.range;
    }).catch(() => {});
    removeBtn.addEventListener("click", () => removeChart(entry));
    rangeSel.addEventListener("change", () => {
      entry.cfg.range = rangeSel.value;
      entry._newest = 0;
      saveCharts();
      refreshChart(entry);
    });
    if (cfg.scope === "video") {
      const addStreamBtn = el("button", "", "+ stream");
      addStreamBtn.type = "button";
      addStreamBtn.title = "Add another stream to this chart";
      head.insertBefore(addStreamBtn, removeBtn);
      const addRow = el("div", "metric-add-stream");
      addRow.hidden = true;
      card.insertBefore(addRow, canvasWrap);
      addStreamBtn.addEventListener("click", () => toggleAddStream(entry, addRow));
    }
    try { await loadScript(CHART_JS); }
    catch (e) { msg.hidden = false; msg.textContent = "Could not load Chart.js (" + e.message + ")"; return; }
    refreshChart(entry);
    entry.timer = setInterval(() => refreshChart(entry, true), 60000);
  }
  async function toggleAddStream(entry, addRow) {
    if (!addRow.hidden) { addRow.hidden = true; return; }
    addRow.innerHTML = "";
    let streams = [];
    try { streams = await api("/api/streams"); }
    catch (e) { toast(e.message, "error"); return; }
    const have = new Set(entry.cfg.streams.map((s) => s.id));
    const avail = streams.filter((s) => !have.has(s.id));
    if (!avail.length) { toast("All streams are already on this chart"); return; }
    const sel = el("select");
    const ph = document.createElement("option");
    ph.value = "";
    ph.textContent = "Add a stream\u2026";
    sel.appendChild(ph);
    avail.forEach((s) => {
      const o = document.createElement("option");
      o.value = s.id;
      o.textContent = s.name + " (" + s.status + ")";
      sel.appendChild(o);
    });
    sel.addEventListener("change", () => {
      if (!sel.value) return;
      entry.cfg.streams.push({ id: sel.value,
                               label: sel.options[sel.selectedIndex].textContent });
      addRow.hidden = true;
      entry._newest = 0;
      saveCharts();
      refreshChart(entry);
    });
    addRow.appendChild(sel);
    addRow.hidden = false;
  }
  function removeChart(entry) {
    clearInterval(entry.timer);
    if (entry.chart) entry.chart.destroy();
    entry.card.remove();
    const i = metricCharts.indexOf(entry);
    if (i >= 0) metricCharts.splice(i, 1);
    saveCharts();
  }
  function chartOptions(unit, showLegend) {
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      resizeDelay: 150,
      interaction: { mode: "nearest", intersect: false },
      scales: {
        x: {
          type: "linear",
          grid: { color: "#2a2f3a" },
          ticks: {
            color: "#9aa2af", maxTicksLimit: 6, autoSkip: true,
            callback: (v) => new Date(v).toLocaleTimeString(
              [], { hour: "2-digit", minute: "2-digit" }),
          },
        },
        y: {
          beginAtZero: true,
          grid: { color: "#2a2f3a" },
          ticks: { color: "#9aa2af" },
          title: { display: !!unit, text: unit, color: "#9aa2af" },
        },
      },
      plugins: {
        legend: { display: showLegend, labels: { color: "#e6e8ec", boxWidth: 12 } },
        tooltip: {
          mode: "nearest", intersect: false,
          callbacks: {
            title: (items) => items.length
              ? new Date(items[0].parsed.x).toLocaleString() : "",
          },
        },
      },
    };
  }
  async function refreshChart(entry, fromTimer) {
    const { cfg } = entry;
    let requests;
    if (cfg.scope === "video") {
      requests = cfg.streams.map((s, i) => ({
        label: s.label,
        color: CHART_COLORS[i % CHART_COLORS.length],
        params: { scope: "video", metric: cfg.metric, range: cfg.range, stream: s.id },
      }));
    } else {
      requests = [{
        label: cfg.metricLabel,
        color: CHART_COLORS[0],
        params: { scope: "system", metric: cfg.metric, range: cfg.range },
      }];
    }
    if (!requests.length) {
      entry.msg.hidden = false;
      entry.msg.textContent = "Add a stream to this chart.";
      return;
    }
    const results = await Promise.all(requests.map(async (r) => {
      try {
        const data = await api("/api/metrics/query?" +
                               new URLSearchParams(r.params).toString());
        return Object.assign({}, r, { data });
      } catch (e) {
        return Object.assign({}, r, { error: e.message });
      }
    }));
    const datasets = results.map((r) => ({
      label: r.label,
      data: ((r.data && r.data.series) || []).map((p) => ({ x: Date.parse(p.t), y: p.v })),
      borderColor: r.color,
      backgroundColor: r.color + "26",
      fill: cfg.scope === "system",
      tension: 0.25,
      pointRadius: 2,
      pointHoverRadius: 5,
      spanGaps: true,
    }));
    const anyData = datasets.some((d) => d.data.length);
    const newest = datasets.reduce(
      (mx, d) => d.data.reduce((m, p) => Math.max(m, p.x), mx), 0);
    if (fromTimer && entry.chart && anyData && newest && newest === entry._newest) return;
    entry._newest = newest;
    const errs = results.filter((r) => r.error);
    if (!anyData) {
      entry.msg.hidden = false;
      if (errs.length === results.length) {
        entry.msg.textContent = errs[0].error;
      } else {
        const mins = Math.round(((metricCatalog && metricCatalog.interval) || 300) / 60);
        entry.msg.textContent = "No data yet \u2014 metrics are collected every " + mins + " min.";
      }
    } else {
      entry.msg.hidden = true;
    }
    const withUnit = results.find((r) => r.data && r.data.unit);
    const unit = withUnit ? withUnit.data.unit : "";
    const showLegend = datasets.length > 1;
    if (!entry.chart) {
      entry.chart = new window.Chart(entry.canvas.getContext("2d"), {
        type: "line",
        data: { datasets },
        options: chartOptions(unit, showLegend),
      });
    } else {
      entry.chart.data.datasets = datasets;
      entry.chart.options.plugins.legend.display = showLegend;
      entry.chart.options.scales.y.title.display = !!unit;
      entry.chart.options.scales.y.title.text = unit;
      entry.chart.update("none");
    }
  }
  function saveCharts() {
    try {
      localStorage.setItem("ffw.monitor.charts",
        JSON.stringify(metricCharts.map((e) => e.cfg)));
    } catch (_) {}
  }
  function restoreCharts() {
    let saved = [];
    try { saved = JSON.parse(localStorage.getItem("ffw.monitor.charts") || "[]"); }
    catch (_) { saved = []; }
    saved.forEach((cfg) => { if (cfg && cfg.metric) addChart(cfg); });
  }
  /* --------------------------------------------------------------- map tab */
  let mapInstance = null;
  const mapMarkers = {};
  let mapLoaded = false;
  async function ensureLeaflet() {
    if (mapLoaded) return;
    if (!document.getElementById("leaflet-css")) {
      await new Promise((resolve) => {
        const link = document.createElement("link");
        link.id = "leaflet-css";
        link.rel = "stylesheet";
        link.href = LEAFLET_CSS;
        link.onload = resolve;
        link.onerror = resolve;
        document.head.appendChild(link);
      });
    }
    await loadScript(LEAFLET_JS);
    delete window.L.Icon.Default.prototype._getIconUrl;
    window.L.Icon.Default.mergeOptions({
      iconUrl: "https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png",
      iconRetinaUrl: "https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png",
      shadowUrl: "https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png",
    });
    mapLoaded = true;
  }
  async function showMapTab() {
    try {
      await ensureLeaflet();
    } catch (err) {
      toast("Could not load the map (" + err.message + ")", "error");
      return;
    }
    if (!mapInstance) {
      mapInstance = window.L.map("camera-map").setView([20, 0], 2);
      window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19, attribution: "&copy; OpenStreetMap contributors",
      }).addTo(mapInstance);
    }
    setTimeout(() => { if (mapInstance) mapInstance.invalidateSize(); }, 60);
    refreshMap();
  }
  async function refreshMap(streams) {
    if (!mapInstance) return;
    if (!streams) {
      try { streams = await api("/api/streams"); } catch (_) { return; }
    }
    const located = streams.filter((s) => s.latitude != null && s.longitude != null);
    const emptyMsg = document.getElementById("map-empty");
    if (emptyMsg) emptyMsg.hidden = located.length > 0;
    const seen = new Set();
    located.forEach((s) => {
      seen.add(s.id);
      let entry = mapMarkers[s.id];
      if (!entry) {
        const marker = window.L.marker([s.latitude, s.longitude]);
        entry = { marker, stream: s, detail: null, badge: null, title: null };
        marker.bindPopup(buildMapPopup(s, entry), { minWidth: 280, maxWidth: 360 });
        marker.on("popupopen", () => startMapDetail(entry));
        marker.on("popupclose", () => stopMapDetail(entry));
        marker.addTo(mapInstance);
        mapMarkers[s.id] = entry;
      } else {
        entry.stream = s;
        const ll = entry.marker.getLatLng();
        if (ll.lat !== s.latitude || ll.lng !== s.longitude) {
          entry.marker.setLatLng([s.latitude, s.longitude]);
        }
        if (entry.title) {
          entry.title.textContent =
            (s.source_kind === "youtube" ? "\u25b6 " : "") + s.name;
        }
        if (entry.badge) {
          entry.badge.className = "badge badge-" + s.status;
          entry.badge.textContent = s.status;
        }
        if (entry.detail && !entry.detail.hidden) {
          const watch = streamWatchable(s);
          if (entry.detail._ui.playBtn) entry.detail._ui.playBtn.hidden = !watch;
          if (!watch && entry.detail._live) closeLivePreview(entry.detail, true);
        }
      }
    });
    Object.keys(mapMarkers).forEach((sid) => {
      if (seen.has(sid)) return;
      stopMapDetail(mapMarkers[sid]);
      mapInstance.removeLayer(mapMarkers[sid].marker);
      delete mapMarkers[sid];
    });
    if (located.length && !mapInstance._fitted) {
      const bounds = window.L.latLngBounds(located.map((s) => [s.latitude, s.longitude]));
      mapInstance.fitBounds(bounds.pad(0.25), { maxZoom: 15 });
      mapInstance._fitted = true;
    }
  }
  function buildMapPopup(stream, entry) {
    const box = el("div", "map-popup");
    entry.title = el("h4", null,
      (stream.source_kind === "youtube" ? "\u25b6 " : "") + stream.name);
    box.appendChild(entry.title);
    const thumbWrap = el("div", "thumb-wrap");
    const img = el("img", "stream-thumb");
    img.alt = "";
    img.hidden = true;
    const msg = el("div", "thumb-msg", "Loading preview\u2026");
    const playBtn = el("button", "thumb-play");
    playBtn.type = "button";
    playBtn.title = "Watch the output in the browser";
    playBtn.setAttribute("aria-label", playBtn.title);
    playBtn.innerHTML = ICONS.play;
    playBtn.hidden = true;
    thumbWrap.appendChild(img);
    thumbWrap.appendChild(msg);
    thumbWrap.appendChild(playBtn);
    box.appendChild(thumbWrap);
    const status = el("div", "map-popup-status");
    entry.badge = el("span", "badge badge-" + stream.status, stream.status);
    status.appendChild(entry.badge);
    box.appendChild(status);
    const detail = { hidden: true, _live: null, _timer: null,
                     _ui: { sid: stream.id, thumbWrap, img, msg, playBtn } };
    entry.detail = detail;
    playBtn.addEventListener("click", () => openLivePreview(detail, entry.stream || stream));
    window.L.DomEvent.disableClickPropagation(box);
    window.L.DomEvent.disableScrollPropagation(box);
    return box;
  }
  function startMapDetail(entry) {
    const detail = entry.detail;
    if (!detail) return;
    detail.hidden = false;
    const { sid, img, msg, playBtn } = detail._ui;
    playBtn.hidden = !streamWatchable(entry.stream);
    loadThumb(sid, img, msg);
    clearInterval(detail._timer);
    detail._timer = setInterval(() => {
      if (!document.hidden && !detail._live) loadThumb(sid, img, msg);
    }, THUMB_REFRESH_MS);
  }
  function stopMapDetail(entry) {
    const detail = entry && entry.detail;
    if (!detail) return;
    clearInterval(detail._timer);
    detail._timer = null;
    closeLivePreview(detail, false);
    detail.hidden = true;
  }
  function closeMapPopups() {
    if (mapInstance) mapInstance.closePopup();
  }
  return { initDashboard, initStreamForm, initStreamEditForm, initVideoForm,
           initMosaicForm, toast };
})();