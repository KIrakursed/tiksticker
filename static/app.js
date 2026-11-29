// TikSticker — логика клиента
const $ = (s) => document.querySelector(s);

const state = { mid: null, kind: null, duration: 0, stickers: [] };
let mode = "static";
let animStart = null, animEnd = null;
const ANIM_MAX = 3.0;

// PWA: сервис-воркер (нужен для установки приложения на телефон)
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

// приём ссылки через «Поделиться» из TikTok (/share → /?shared=…)
window.addEventListener("DOMContentLoaded", () => {
  const shared = new URLSearchParams(location.search).get("shared");
  if (!shared) return;
  document.querySelector('[data-tab="video"]').click();
  $("#urlInput").value = shared;
  setStatus($("#step1status"), "Получено из TikTok: скачиваю видео…");
  $("#fetchBtn").click();
});

/* ---------- утилиты ---------- */

function show(el) { el.classList.remove("hidden"); }
function hide(el) { el.classList.add("hidden"); }

async function api(path, body) {
  const opts = body instanceof FormData
    ? { method: "POST", body }
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opts);
  if (!r.ok) {
    let detail = "Ошибка " + r.status;
    try { detail = (await r.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return r.json();
}

function setStatus(el, text, cls) {
  if (!text) { hide(el); return; }
  el.textContent = text;
  el.className = "status " + (cls || "");
  show(el);
}

/* ---------- вкладки ---------- */

document.querySelectorAll(".tab-btn").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    const tiktok = b.dataset.tab === "tiktok";
    $("#srcTiktok").classList.toggle("hidden", !tiktok);
    $("#srcVideo").classList.toggle("hidden", tiktok);
    // панель нарезки видео видна только в видео-режиме и когда видео загружено
    $("#step2").classList.toggle("hidden", tiktok || state.mid === null);
  });
});

/* ---------- режим 1: готовые стикеры TikTok ---------- */

$("#grabStickersBtn").addEventListener("click", async () => {
  const urls = $("#urlList").value.split("\n").map((s) => s.trim()).filter(Boolean);
  if (!urls.length) { setStatus($("#srcTiktokStatus"), "Вставь хотя бы один адрес картинки стикера", "error"); return; }
  const btn = $("#grabStickersBtn");
  btn.disabled = true;
  setStatus($("#srcTiktokStatus"), `Забираю ${urls.length} стикер(ов) из TikTok…`);
  try {
    const data = await api("/api/sticker/from-urls", { urls });
    data.stickers.forEach(addSticker);
    let msg = `Готово: добавлено ${data.stickers.length}`;
    if (data.errors.length) {
      msg += ", ошибки: " + data.errors.map((e) => `${e.url.slice(0, 40)}… — ${e.error}`).join("; ");
      setStatus($("#srcTiktokStatus"), msg, data.stickers.length ? "ok" : "error");
    } else {
      setStatus($("#srcTiktokStatus"), msg + " 🎉", "ok");
    }
  } catch (e) {
    setStatus($("#srcTiktokStatus"), "Не получилось: " + e.message, "error");
  } finally {
    btn.disabled = false;
  }
});

const imgDrop = $("#imgDrop");
$("#imgInput").addEventListener("change", (e) => { if (e.target.files.length) uploadImages(e.target.files); });
imgDrop.addEventListener("dragover", (e) => { e.preventDefault(); imgDrop.classList.add("dragover"); });
imgDrop.addEventListener("dragleave", () => imgDrop.classList.remove("dragover"));
imgDrop.addEventListener("drop", (e) => {
  e.preventDefault(); imgDrop.classList.remove("dragover");
  if (e.dataTransfer.files.length) uploadImages(e.dataTransfer.files);
});

async function uploadImages(fileList) {
  const form = new FormData();
  [...fileList].forEach((f) => form.append("files", f));
  setStatus($("#srcTiktokStatus"), `Обрабатываю ${fileList.length} файл(ов)…`);
  try {
    const data = await api("/api/sticker/from-files", form);
    data.stickers.forEach(addSticker);
    let msg = `Готово: добавлено ${data.stickers.length}`;
    if (data.errors.length) msg += ", ошибки: " + data.errors.map((e) => `${e.url} — ${e.error}`).join("; ");
    setStatus($("#srcTiktokStatus"), msg, data.stickers.length ? "ok" : "error");
  } catch (e) {
    setStatus($("#srcTiktokStatus"), "Не получилось: " + e.message, "error");
  }
}

/* ---------- режим 2: получить видео ---------- */

$("#fetchBtn").addEventListener("click", async () => {
  const url = $("#urlInput").value.trim();
  if (!url) { setStatus($("#step1status"), "Вставь ссылку на видео TikTok", "error"); return; }
  $("#fetchBtn").disabled = true;
  setStatus($("#step1status"), "Скачиваю видео из TikTok, это займёт до полуминуты…");
  try {
    const data = await api("/api/fetch", { url });
    setStatus($("#step1status"), "Готово!", "ok");
    onMedia(data);
  } catch (e) {
    setStatus($("#step1status"), "Не получилось: " + e.message + " — попробуй скачать видео вручную и загрузить файлом ниже.", "error");
  } finally {
    $("#fetchBtn").disabled = false;
  }
});

$("#urlInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#fetchBtn").click(); });

const dz = $("#dropzone");
$("#fileInput").addEventListener("change", (e) => { if (e.target.files[0]) uploadFile(e.target.files[0]); });
dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
dz.addEventListener("drop", (e) => {
  e.preventDefault(); dz.classList.remove("dragover");
  const f = e.dataTransfer.files[0];
  if (f) uploadFile(f);
});

async function uploadFile(file) {
  const form = new FormData();
  form.append("file", file);
  $("#fileInput").disabled = true;
  setStatus($("#step1status"), "Загружаю видео (" + Math.round(file.size / 1048576) + " МБ)…");
  try {
    const data = await api("/api/upload", form);
    setStatus($("#step1status"), "Готово!", "ok");
    onMedia(data);
  } catch (e) {
    setStatus($("#step1status"), "Не получилось: " + e.message, "error");
  } finally {
    $("#fileInput").disabled = false;
  }
}

/* ---------- шаг 2 (видео): нарезка ---------- */

function onMedia(data) {
  state.mid = data.mid;
  state.kind = data.kind;
  if (data.kind === "video") {
    state.duration = data.duration;
    const p = $("#player");
    p.src = data.video_url;
    show($("#videoWrap"));
    hide($("#photosWrap"));
    show($("#staticCtl"));
    show($('[data-mode="anim"]'));
    show($("#step2"));
    $("#step2").scrollIntoView({ behavior: "smooth" });
  } else {
    hide($("#videoWrap"));
    show($("#photosWrap"));
    const wrap = $("#photosWrap");
    wrap.querySelectorAll(".photo-card").forEach((n) => n.remove());
    (data.photos || []).forEach((src, i) => {
      const card = document.createElement("div");
      card.className = "photo-card";
      const img = document.createElement("img");
      img.src = src;
      const btn = document.createElement("button");
      btn.textContent = "→ стикер";
      btn.onclick = () => createSticker({ kind: "photo", mid: state.mid, index: i }, btn);
      card.append(img, btn);
      wrap.appendChild(card);
    });
    hide($("#staticCtl"));
    hide($("#animCtl"));
    $('[data-mode="anim"]').classList.add("hidden");
    $('[data-mode="static"]').classList.add("hidden");
    show($("#step2"));
    $("#step2").scrollIntoView({ behavior: "smooth" });
  }
}

const player = $("#player");
player.addEventListener("timeupdate", () => {
  $("#curTime").textContent = player.currentTime.toFixed(2);
});

document.querySelectorAll(".mode-btn").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll(".mode-btn").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    mode = b.dataset.mode;
    if (state.kind === "video") {
      $("#staticCtl").classList.toggle("hidden", mode !== "static");
      $("#animCtl").classList.toggle("hidden", mode !== "anim");
    }
  });
});

$("#grabBtn").addEventListener("click", () => {
  createSticker({ kind: "static", mid: state.mid, t: player.currentTime });
});

$("#startBtn").addEventListener("click", () => {
  animStart = player.currentTime;
  if (animEnd !== null && animEnd - animStart > ANIM_MAX) animStart = animEnd - ANIM_MAX;
  if (animEnd !== null && animEnd - animStart < 0) animEnd = null;
  renderAnimLabels();
});

$("#endBtn").addEventListener("click", () => {
  animEnd = player.currentTime;
  if (animStart !== null && animEnd - animStart > ANIM_MAX) animStart = animEnd - ANIM_MAX;
  renderAnimLabels();
});

function renderAnimLabels() {
  $("#animStartLabel").textContent = animStart === null ? "—" : animStart.toFixed(2);
  $("#animEndLabel").textContent = animEnd === null ? "—" : animEnd.toFixed(2);
}

$("#animMakeBtn").addEventListener("click", () => {
  if (animStart === null || animEnd === null) { alert("Отметь сначала начало и конец отрезка"); return; }
  const start = Math.min(animStart, animEnd), end = Math.max(animStart, animEnd);
  if (end - start < 0.5) { alert("Отрезок должен быть хотя бы полсекунды"); return; }
  createSticker({ kind: "anim", mid: state.mid, start, end });
});

$("#autoBtn").addEventListener("click", async (e) => {
  if (!state.mid) return;
  e.target.disabled = true;
  try {
    const data = await api("/api/auto?mid=" + state.mid, {});
    data.stickers.forEach(addSticker);
  } catch (err) {
    alert(err.message);
  } finally {
    e.target.disabled = false;
  }
});

async function createSticker(body, btn) {
  if (btn) btn.disabled = true;
  try {
    const s = await api("/api/create", body);
    addSticker(s);
  } catch (e) {
    alert(e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ---------- сетка стикеров (общая) ---------- */

function addSticker(s) {
  if (state.stickers.some((x) => x.sid === s.sid)) return;
  state.stickers.push(s);
  show($("#collectCard"));
  show($("#step3"));

  const item = document.createElement("div");
  item.className = "sticker-item";
  item.dataset.sid = s.sid;
  const img = document.createElement("img");
  img.src = s.url;
  const kb = document.createElement("span");
  kb.className = "kb";
  kb.textContent = (s.animated ? "🎞 " : "") + s.kb + " КБ";
  const del = document.createElement("button");
  del.className = "del";
  del.textContent = "✕";
  del.title = "Удалить";
  del.onclick = () => {
    state.stickers = state.stickers.filter((x) => x.sid !== s.sid);
    item.remove();
    if (!state.stickers.length) { hide($("#collectCard")); hide($("#step3")); }
    updateHint();
  };
  item.append(img, kb, del);
  $("#stickerGrid").appendChild(item);
  updateHint();
}

function updateHint() {
  $("#gridHint").classList.toggle("hidden", state.stickers.length >= 3);
}

/* ---------- шаг 3: пак ---------- */

$("#packBtn").addEventListener("click", async (e) => {
  if (!state.stickers.length) { alert("Сначала добавь стикеры"); return; }
  e.target.disabled = true;
  try {
    const data = await api("/api/pack", {
      name: $("#packName").value,
      author: $("#packAuthor").value,
      sids: state.stickers.map((s) => s.sid),
    });
    $("#zipLink").href = data.zip_url;
    $("#zipLink").setAttribute("download", data.zip_url.split("/").pop());
    $("#packInfo").textContent = `${data.count} стикеров · ${data.kb} КБ`;
    show($("#packResult"));
    $("#packResult").scrollIntoView({ behavior: "smooth" });
  } catch (err) {
    alert(err.message);
  } finally {
    e.target.disabled = false;
  }
});
