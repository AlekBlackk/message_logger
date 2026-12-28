"""Web viewer for the message log databases.

Browsing uses read-only connections. Confirmed deletions write to the selected database.
Binds to localhost by default — reach it through an SSH tunnel, or set
--host 0.0.0.0 together with VIEWER_TOKEN.

    python -m app.viewer                      # all *.db in data/
    python -m app.viewer --db data/sadmoreee.db --db data/pump_it_up.db --port 8080
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from functools import lru_cache
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import parse_qs, urlencode, urlparse

BASE_DIR = Path(__file__).resolve().parents[1]
PAGE_SIZE = 50
PREVIEW_WORKERS = BoundedSemaphore(2)


@lru_cache(maxsize=128)
def _video_preview(path: Path, size: int, modified_ns: int) -> bytes:
    # File metadata in the cache key invalidates a frame when media is replaced.
    with PREVIEW_WORKERS:
        try:
            result = subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-loglevel", "error",
                    "-protocol_whitelist", "file",
                    "-format_whitelist", "mov,matroska,webm,avi,mpeg,mpegts,flv,ogg",
                    "-threads", "1", "-i", str(path), "-map", "0:v:0", "-an",
                    "-filter_threads", "1",
                    "-vf", "scale=320:320:force_original_aspect_ratio=decrease,thumbnail=12",
                    "-frames:v", "1", "-c:v", "mjpeg", "-threads", "1",
                    "-f", "image2pipe", "pipe:1",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                check=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return b""
    return result.stdout

PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Журнал сообщений</title>
<style>
:root {
  color-scheme: light;
  --bg: #edf2f5; --card: #fff; --field: #f3f6f8; --line: #d7e1e8;
  --text: #192e3d; --muted: #536978; --accent: #12699b; --selected: #176f9f;
  --soft: #e2eff7; --del: #993e45; --del-bg: #f9e9eb; --edit: #75551b; --edit-bg: #f6efdb;
  --width: 1024px; --hh: 0px;
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --bg: #111d28; --card: #1b2b39; --field: #223544; --line: #344755;
    --text: #eef4f8; --muted: #acbdca; --accent: #83caff; --selected: #27638b;
    --soft: #293f51; --del: #ffb6b9; --del-bg: #44313c; --edit: #f0cb8c; --edit-bg: #403c31;
  }
}
* { box-sizing: border-box }
body { margin: 0; background: var(--bg); color: var(--text); font: 15px/1.5 "Segoe UI", system-ui, sans-serif }
header { position: sticky; top: 0; z-index: 10; background: var(--card); border-bottom: 1px solid var(--line); padding: 14px 18px }
.bar, main { max-width: var(--width); margin: 0 auto }
.bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px }
.bar + .bar { margin-top: 9px }
input, select, button { font: inherit; font-size: 14px; color: var(--text); background: var(--field); border: 1px solid var(--line); border-radius: 9px; padding: 7px 10px }
button { cursor: pointer }
button:hover, select:hover { border-color: var(--accent) }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px }
::placeholder { color: var(--muted); opacity: 1 }
#q { flex: 1 1 200px; min-width: 0 }
select { max-width: 200px }
.seg, .chips { display: inline-flex; align-items: center; gap: 3px }
.seg { padding: 3px; border-radius: 10px; background: var(--field) }
.seg button, .chips button { background: transparent; border: 0; color: var(--muted); font-weight: 600 }
.seg button { padding: 6px 13px; border-radius: 7px }
.seg .on { background: var(--selected); color: white }
.chips button { padding: 6px 9px; border-radius: 16px; font-size: 13px }
.chips .on, .chips button:hover { background: var(--soft); color: var(--accent) }
.toggle { font-weight: 600; color: var(--muted) }
.toggle.on { background: var(--soft); color: var(--accent); border-color: var(--accent) }
#refresh { font-size: 20px; line-height: 1; min-height: 37px; width: 40px }
#filter-toggle { display: none }
.dates { display: flex; gap: 6px; align-items: center; color: var(--muted) }
.dates input { width: 142px; min-width: 0 }
#count { margin-left: auto; color: var(--muted); font-size: 13px; font-variant-numeric: tabular-nums }
#result { color: var(--muted); font-size: 13px }
#result:empty { display: none }
#reset { color: var(--accent); background: transparent; border: 0 }
#manage { color: var(--accent) }
#selection[hidden], .pick { display: none }
body.selecting .pick { display: block; align-self: flex-start; margin: 8px 0; width: 20px; height: 20px; accent-color: var(--selected) }
body.selecting .card { cursor: pointer }
.card:has(.pick:checked) { border-color: var(--accent) }
#selection button { color: var(--del) }
button:disabled { opacity: .55; cursor: default }
main { width: calc(100% - 36px); padding-bottom: 64px }
.day { position: sticky; top: var(--hh); z-index: 5; display: flex; justify-content: center; padding: 14px 0 10px; pointer-events: none }
.day span { background: var(--field); color: var(--muted); border: 1px solid var(--line); border-radius: 20px; padding: 3px 13px; font-size: 13px; font-weight: 600 }
.card { display: flex; gap: 12px; background: var(--card); border: 1px solid var(--line); border-radius: 13px; padding: 13px 16px; margin-bottom: 8px }
.ava { flex: none; width: 38px; height: 38px; border-radius: 50%; display: grid; place-items: center; color: white; font-weight: 650; text-decoration: none }
.body { flex: 1; min-width: 0 }
.meta, .status { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 8px }
.meta { font-size: 13px; color: var(--muted); overflow-wrap: anywhere }
.name { color: var(--text); font-weight: 650; font-size: 15px; text-decoration: none }
a.name:hover, .link:hover { text-decoration: underline }
.uid { color: var(--accent); background: var(--soft); border: 0; font: 12px/1.5 Consolas, monospace; padding: 1px 5px; border-radius: 5px }
.status { margin-left: auto; font-size: 12px; font-variant-numeric: tabular-nums }
.badge { border-radius: 6px; padding: 1px 7px; font-weight: 600 }
.del { color: var(--del); background: var(--del-bg) }
.edit { color: var(--edit); background: var(--edit-bg) }
.text, .edits { white-space: pre-wrap; overflow-wrap: anywhere }
.text { font-size: 16px; margin-top: 5px }
.text.clamp { display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; overflow: hidden }
.more { border: 0; background: transparent; color: var(--accent); padding: 4px 0 }
.media { margin-top: 8px; color: var(--muted) }
.media img, .media video { display: block; max-width: 100%; max-height: 300px; border-radius: 10px }
.media audio { max-width: 100% }
.media a, .link { color: var(--accent) }
.edits { margin-top: 8px; padding: 7px 11px; background: var(--field); border-left: 3px solid var(--edit); border-radius: 2px 8px 8px 2px; font-size: 14px }
.edits .edit-date { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums }
.edits .old { color: var(--muted); text-decoration: line-through }
.edits .new + .edit-date, .edits .new + .old { margin-top: 8px }
.end { text-align: center; color: var(--muted); padding: 24px 0 }
#top { position: fixed; right: 16px; bottom: 16px; z-index: 6; border-radius: 20px }
@media (max-width: 700px) {
  header { padding: 9px 12px; max-height: 65dvh; overflow-y: auto }
  .bar { gap: 6px }
  #db { max-width: 38% }
  #q { flex: 1 1 52% }
  .seg { margin-right: auto }
  #filter-toggle { display: inline-block }
  #filter-toggle[aria-expanded="false"] { color: var(--accent) }
  header:has(#filter-toggle[aria-expanded="false"]) :is(.filter-row, .dates, #reset) { display: none }
  .filter-row select { flex: 1 1 110px; min-width: 0; max-width: 100% }
  .chips { width: 100% }
  .dates { flex: 1 1 100% }
  .dates input { width: calc(50% - 14px) }
  #count { margin-left: 0; font-size: 12px; white-space: nowrap }
  main { width: calc(100% - 16px) }
  .card { padding: 11px; gap: 8px }
  .ava { width: 31px; height: 31px; font-size: 13px }
  .status { margin-left: 0; flex-basis: 100% }
  .day { padding: 8px 0 }
}
</style>
</head>
<body>
<header>
<div class="bar">
  <select id="db" title="Аккаунт"></select>
  <input id="q" type="search" aria-label="Поиск по тексту, автору или чату" placeholder="Поиск по тексту, автору, чату" autocomplete="off">
  <div class="seg" role="group" aria-label="Тип события"><button id="k-all" class="on" aria-pressed="true">Все</button><button id="k-deleted" aria-pressed="false">Удалённые</button><button id="k-edited" aria-pressed="false">Изменённые</button></div>
  <button id="filter-toggle" aria-expanded="false" aria-controls="facets period">Фильтры</button>
  <button id="refresh" title="Обновить" aria-label="Обновить журнал">↻</button>
</div>
<div class="bar filter-row" id="facets">
  <select id="chat" title="Чат"></select>
  <select id="sender" title="Отправитель"></select>
  <select id="media" title="Вложение"></select>
  <button id="owner-only" class="toggle" aria-pressed="false" title="Только сообщения владельцев и админов групп">👑 Владельцы</button>
  <div class="chips" id="chips">
    <button data-d="all" class="on">Всё</button><button data-d="0">Сегодня</button><button data-d="1">Вчера</button><button data-d="7">7 дн</button><button data-d="30">30 дн</button>
  </div>
</div>
<div class="bar" id="period">
  <div class="dates"><input id="from" type="date" title="С"> — <input id="to" type="date" title="По"></div>
  <button id="reset">Сбросить</button>
  <span id="count" role="status"></span>
  <span id="result" role="status"></span>
  <button id="manage" disabled aria-pressed="false">Выбрать</button>
</div>
<div class="bar" id="selection" hidden>
  <button id="remove-picked" disabled>Удалить выбранные</button>
  <button id="remove-all">Удалить все найденные</button>
</div>
</header>
<main><div id="list"></div><div id="sentinel" class="end"></div></main>
<button id="top" hidden>↑ Вверх</button>
<script>
const $ = id => document.getElementById(id);
const state = {db: "", chat: "", sender: "", media: "", owner: "", kind: "all", q: "", from: "", to: "", offset: 0, loading: false, done: false, gen: 0};
const picked = new Map();
let deleting = false;
const fmtTime = ts => new Date(ts * 1000).toLocaleTimeString("ru-RU", {hour: "2-digit", minute: "2-digit", second: "2-digit"});
const fmtDateTime = ts => new Date(ts * 1000).toLocaleString("ru-RU", {day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit"});
const fmtDay = ts => new Date(ts * 1000).toLocaleDateString("ru-RU", {weekday: "long", day: "numeric", month: "long", year: "numeric"});
const dayKey = ts => new Date(ts * 1000).toDateString();
const isoDay = d => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");

async function api(path, params) {
  const r = await fetch(path + "?" + new URLSearchParams(params));
  if (r.status === 401) { location.reload(); throw new Error("unauthorized"); }
  return r.json();
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

// "to" is inclusive in the UI, exclusive in the API: add one day.
function range() {
  const out = {};
  if (state.from) out.from = Math.floor(new Date(state.from + "T00:00:00").getTime() / 1000);
  if (state.to) out.to = Math.floor(new Date(state.to + "T00:00:00").getTime() / 1000) + 86400;
  return out;
}

function filters() {
  return {db: state.db, kind: state.kind, chat: state.chat, sender: state.sender, media: state.media, owner: state.owner, q: state.q, ...range()};
}

function mediaBlock(m) {
  if (!m.media_url) return m.media_type ? el("div", "media", "[" + m.media_type + " — файл не сохранён]") : null;
  const box = el("div", "media");
  const mime = m.media_mime || "";
  if (mime.startsWith("image/")) { const i = el("img"); i.alt = "Изображение из сообщения"; i.loading = "lazy"; i.src = m.media_url; box.append(i); }
  else if (mime.startsWith("video/")) {
    const v = el("video");
    v.controls = true;
    v.preload = "none";
    if (m.preview_url) v.poster = m.preview_url;
    v.src = m.media_url;
    box.append(v);
  }
  else if (mime.startsWith("audio/")) { const a = el("audio"); a.controls = true; a.preload = "none"; a.src = m.media_url; box.append(a); }
  else { const a = el("a", "", "Скачать: " + (m.media_type || "файл")); a.href = m.media_url; box.append(a); }
  return box;
}

// A t.me/<username> link always opens the profile. tg://user?id= only works for
// positive user IDs when the local Telegram app already knows that user.
const profileUrl = m => m.sender_username ? "https://t.me/" + m.sender_username : (m.sender_id > 0 ? "tg://user?id=" + m.sender_id : "");
const displayName = m => m.sender_name || (m.is_owner ? (m.chat_title || "Владелец") : "—");
const avatarColor = id => "hsl(" + (Math.abs(Number(id) || 0) * 47 % 360) + " 40% 32%)";

const URL_RE = /(https?:\/\/[^\s<>"]+|(?:^|(?<=\s))(?:t\.me|www\.)[^\s<>"]+)/g;

// Builds nodes instead of innerHTML so message text can never inject markup.
function linkify(text) {
  const out = [];
  let last = 0;
  for (const match of text.matchAll(URL_RE)) {
    const url = match[0].replace(/[.,!?;:)\]]+$/, "");
    if (match.index > last) out.push(document.createTextNode(text.slice(last, match.index)));
    const a = el("a", "link", url);
    a.href = /^https?:/.test(url) ? url : "https://" + url;
    a.target = "_blank"; a.rel = "noopener noreferrer";
    a.onclick = e => e.stopPropagation();
    out.push(a);
    last = match.index + url.length;
  }
  if (last < text.length) out.push(document.createTextNode(text.slice(last)));
  return out;
}

function avatar(m) {
  const url = profileUrl(m);
  const label = displayName(m);
  const a = el(url ? "a" : "div", "ava", (label === "—" ? "?" : label.trim().charAt(0).toUpperCase()) || "?");
  a.style.background = avatarColor(m.sender_id ?? m.chat_id);
  if (url) { a.href = url; a.title = "Открыть профиль в Telegram"; }
  return a;
}

// Recheck after a resize: a short desktop message can wrap to five lines on mobile.
const textObserver = new ResizeObserver(entries => {
  for (const {target} of entries) {
    const button = target.nextElementSibling;
    if (target.classList.contains("clamp")) button.hidden = target.scrollHeight <= target.clientHeight + 1;
  }
});

function card(m) {
  const c = el("div", "card");
  const pick = el("input", "pick");
  pick.type = "checkbox";
  pick.setAttribute("aria-label", "Выбрать сообщение " + m.msg_id + " из чата " + (m.chat_title || m.chat_id));
  pick.onchange = () => {
    const key = m.chat_id + ":" + m.msg_id;
    if (pick.checked) picked.set(key, [m.chat_id, m.msg_id]);
    else picked.delete(key);
    $("remove-picked").textContent = picked.size ? "Удалить выбранные (" + picked.size + ")" : "Удалить выбранные";
    $("remove-picked").disabled = !picked.size;
  };
  c.append(pick);
  c.onclick = event => {
    if ($("selection").hidden || event.target.closest("a, button, input, video, audio")) return;
    if (!window.getSelection()?.toString()) pick.click();
  };
  const body = el("div", "body");
  const meta = el("div", "meta");
  const url = profileUrl(m);
  const label = (m.is_owner ? "👑 " : "") + displayName(m);
  const name = el(url ? "a" : "span", "name", label);
  if (url) { name.href = url; name.title = "Открыть профиль в Telegram"; }
  meta.append(name);
  if (m.sender_username) meta.append(el("span", "", "@" + m.sender_username));
  if (m.sender_id) {
    const uid = el("button", "uid", "ID " + m.sender_id);
    uid.title = "Скопировать ID";
    uid.onclick = () => navigator.clipboard.writeText(String(m.sender_id)).then(() => {
      uid.textContent = "скопировано"; setTimeout(() => uid.textContent = "ID " + m.sender_id, 1200);
    });
    meta.append(uid);
  }
  const status = el("span", "status");
  const sent = el("span", "", fmtTime(m.date));
  sent.title = "Отправлено: " + fmtDateTime(m.date);
  status.append(sent);
  if (m.deleted) status.append(el("span", "badge del", m.deleted_at ? "Удалено · " + fmtDateTime(m.deleted_at) : "Удалено"));
  if (m.edits.length) {
    const lastEdit = m.edits[m.edits.length - 1];
    const base = "Изменено ×" + m.edits.length;
    status.append(el("span", "badge edit", lastEdit.date ? base + " · " + fmtDateTime(lastEdit.date) : base));
  }
  meta.append(el("span", "", "в " + (m.chat_title || "—")), status);
  c.append(avatar(m), body);
  body.append(meta);
  if (m.text) {
    const t = el("div", "text clamp");
    t.append(...linkify(m.text));
    const more = el("button", "more", "Показать полностью");
    more.hidden = true;
    more.setAttribute("aria-expanded", "false");
    const toggleText = () => {
      const collapsed = t.classList.toggle("clamp");
      more.textContent = collapsed ? "Показать полностью" : "Свернуть";
      more.setAttribute("aria-expanded", String(!collapsed));
    };
    more.onclick = toggleText;
    t.onclick = () => {
      if ($("selection").hidden && !more.hidden && !window.getSelection()?.toString()) toggleText();
    };
    body.append(t, more);
    textObserver.observe(t);
  }
  const media = mediaBlock(m);
  if (media) body.append(media);
  if (m.edits.length) {
    const box = el("div", "edits");
    for (const e of m.edits) {
      if (e.date) box.append(el("div", "edit-date", fmtDateTime(e.date)));
      box.append(el("div", "old", e.old_text || "—"), el("div", "new", e.new_text || "—"));
    }
    body.append(box);
  }
  return c;
}

const eventTs = m => {
  const lastEdit = m.edits.length ? (m.edits[m.edits.length - 1].date || 0) : 0;
  if (state.kind === "deleted") return m.deleted_at || m.date;
  if (state.kind === "edited") return lastEdit || m.date;
  return Math.max(m.deleted_at || 0, lastEdit) || m.date;
};

async function loadMore() {
  if (state.loading || state.done) return;
  state.loading = true;
  const gen = state.gen;
  const data = await api("/api/messages", {...filters(), offset: state.offset});
  if (gen !== state.gen) return;
  const list = $("list");
  let lastDay = list.dataset.lastDay || "";
  for (const m of data.items) {
    const ts = eventTs(m);
    const k = dayKey(ts);
    if (k !== lastDay) { { const d = el("div", "day"); d.append(el("span", "", fmtDay(ts))); list.append(d); }; lastDay = k; }
    list.append(card(m));
  }
  list.dataset.lastDay = lastDay;
  state.offset += data.items.length;
  if (data.total !== undefined) {
    $("count").textContent = "Найдено: " + data.total;
    $("manage").disabled = !data.total;
  }
  state.done = !data.has_more;
  $("sentinel").textContent = !state.offset ? "Ничего не найдено" : state.done ? "Это всё" : "";
  state.loading = false;
  if (!state.done) checkSentinel();
}

function resetList() {
  $("result").textContent = "";
  selectionMode(false);
  $("manage").disabled = true;
  state.gen++; state.offset = 0; state.done = false; state.loading = false;
  textObserver.disconnect();
  $("list").replaceChildren(); $("list").dataset.lastDay = "";
  const active = [state.chat, state.sender, state.media, state.owner, state.from || state.to].filter(Boolean).length;
  $("filter-toggle").textContent = active ? "Фильтры · " + active : "Фильтры";
  $("sentinel").textContent = "";
  window.scrollTo(0, 0);
  return loadMore();
}

function selectionMode(on) {
  document.body.classList.toggle("selecting", on);
  $("selection").hidden = !on;
  $("manage").textContent = on ? "Отмена" : "Выбрать";
  $("manage").setAttribute("aria-pressed", String(on));
  picked.clear();
  for (const box of document.querySelectorAll(".pick:checked")) box.checked = false;
  $("remove-picked").disabled = true;
  $("remove-picked").textContent = "Удалить выбранные";
}

async function deletionRequest(action, payload) {
  const r = await fetch("/api/delete/" + action, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
  });
  if (r.status === 401) { location.reload(); throw new Error("Требуется вход"); }
  const result = await r.json();
  if (!r.ok) throw new Error(result.error || "Не удалось удалить записи.");
  return result;
}

async function removeMessages(mode) {
  if (deleting || $("selection").hidden) return;
  deleting = true;
  const gen = state.gen;
  const payload = {filters: filters(), mode};
  if (mode === "selected") payload.keys = [...picked.values()];
  try {
    const preview = await deletionRequest("preview", payload);
    if (state.gen !== gen || $("selection").hidden ||
        (mode === "selected" && JSON.stringify(payload.keys) !== JSON.stringify([...picked.values()]))) return;
    if (!preview.count) { await reloadAll(); return; }
    const db = $("db").selectedOptions[0].textContent;
    const scope = mode === "selected" ? "выбранные записи" : "все найденные записи";
    if (!confirm("Удалить " + scope + " из журнала «" + db + "»?\nКоличество: " + preview.count +
        ". История правок тоже будет удалена. Переписка в Telegram сохранится.")) return;
    const result = await deletionRequest("confirm", {...payload, fingerprint: preview.fingerprint});
    await reloadAll();
    $("result").textContent = "Удалено из журнала: " + result.count;
  } catch (error) {
    alert(error.message);
  } finally {
    deleting = false;
  }
}

function checkSentinel() {
  if ($("sentinel").getBoundingClientRect().top < innerHeight + 600) loadMore();
}

function fill(sel, first, items, current) {
  const previousLabel = sel.selectedOptions[0]?.textContent;
  sel.replaceChildren(new Option(first, ""));
  for (const [value, label] of items) sel.append(new Option(label, value));
  // Keep the scope after deleting its last match until the user resets the filter.
  if (current && !items.some(([value]) => String(value) === current)) {
    const label = (previousLabel || current).replace(/ \(\d+\)$/, "");
    sel.append(new Option(label + " (0)", current));
  }
  sel.value = current;
}

async function loadFacets(gen) {
  const f = await api("/api/facets", {db: state.db, kind: state.kind, ...range()});
  if (gen !== state.gen) return;
  fill($("chat"), "Все чаты", f.chats.map(c => [c.chat_id, c.title + " (" + c.count + ")"]), state.chat);
  fill($("sender"), "Все отправители", f.senders.map(s => [s.name, s.name + " (" + s.count + ")"]), state.sender);
  const media = [["none", "Только текст (" + f.text_only + ")"], ...f.media.map(m => [m.type, m.type + " (" + m.count + ")"])];
  fill($("media"), "Любые вложения", media, state.media);
  state.chat = $("chat").value; state.sender = $("sender").value; state.media = $("media").value;
}

async function reloadAll() {
  const gen = ++state.gen;
  selectionMode(false);
  $("manage").disabled = true;
  state.loading = true;
  await loadFacets(gen);
  if (gen === state.gen) await resetList();
}

function setChip(value) {
  for (const b of $("chips").children) {
    const selected = b.dataset.d === value;
    b.classList.toggle("on", selected);
    b.setAttribute("aria-pressed", String(selected));
  }
}

function applyChip(value) {
  setChip(value);
  if (value === "all") { state.from = state.to = ""; }
  else {
    const to = new Date(), from = new Date();
    from.setDate(from.getDate() - Number(value));
    if (value === "1") to.setDate(to.getDate() - 1);
    state.from = isoDay(from); state.to = isoDay(to);
  }
  $("from").value = state.from; $("to").value = state.to;
  reloadAll();
}

async function init() {
  $("manage").onclick = () => selectionMode($("selection").hidden);
  $("remove-picked").onclick = () => removeMessages("selected");
  $("remove-all").onclick = () => removeMessages("matching");
  setChip("all");
  $("filter-toggle").onclick = e => {
    const button = e.currentTarget;
    button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
  };
  const dbs = (await api("/api/dbs", {})).dbs;
  for (const d of dbs) $("db").append(new Option(d.label, d.id));
  state.db = dbs.length ? dbs[0].id : "";
  $("db").hidden = dbs.length < 2;
  $("db").onchange = e => { state.db = e.target.value; state.chat = state.sender = state.media = ""; reloadAll(); };
  for (const key of ["chat", "sender", "media"]) $(key).onchange = e => { state[key] = e.target.value; resetList(); };
  $("owner-only").onclick = e => {
    state.owner = state.owner ? "" : "1";
    const on = Boolean(state.owner);
    e.currentTarget.classList.toggle("on", on);
    e.currentTarget.setAttribute("aria-pressed", String(on));
    resetList();
  };
  let t;
  $("q").oninput = e => {
    clearTimeout(t);
    selectionMode(false);
    $("manage").disabled = true;
    t = setTimeout(() => { state.q = e.target.value.trim(); resetList(); }, 250);
  };
  for (const k of ["all", "deleted", "edited"]) {
    $("k-" + k).onclick = () => {
      state.kind = k; state.chat = state.sender = state.media = "";
      for (const kind of ["all", "deleted", "edited"]) {
        $("k-" + kind).classList.toggle("on", k === kind);
        $("k-" + kind).setAttribute("aria-pressed", String(k === kind));
      }
      reloadAll();
    };
  }
  $("chips").onclick = e => { if (e.target.dataset.d) applyChip(e.target.dataset.d); };
  for (const id of ["from", "to"]) $(id).onchange = e => { state[id] = e.target.value; setChip(""); reloadAll(); };
  $("reset").onclick = () => {
    clearTimeout(t);
    state.chat = state.sender = state.media = state.owner = state.q = ""; $("q").value = "";
    $("owner-only").classList.remove("on");
    $("owner-only").setAttribute("aria-pressed", "false");
    applyChip("all");
  };
  $("refresh").onclick = reloadAll;
  $("top").onclick = () => window.scrollTo({top: 0, behavior: "smooth"});
  addEventListener("scroll", () => { $("top").hidden = scrollY < 800; checkSentinel(); }, {passive: true});
  const header = document.querySelector("header");
  new ResizeObserver(() => document.documentElement.style.setProperty("--hh", header.offsetHeight + "px")).observe(header);
  reloadAll();
}
init();
</script>
</body>
</html>
"""


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Inclusive byte span for a single-range "bytes=a-b" header, or None to send the whole file."""
    if not header or not header.startswith("bytes=") or "," in header or size == 0:
        return None
    first, _, last = header[6:].strip().partition("-")
    try:
        if first:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        else:  # "bytes=-N" asks for the last N bytes
            start, end = max(size - int(last), 0), size - 1
    except ValueError:
        return None
    return (start, end) if start <= end else None


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _int_param(query: dict, key: str) -> int | None:
    value = query.get(key, [""])[0]
    return int(value) if value.lstrip("-").isdigit() else None


def _kind(query: dict) -> str:
    value = query.get("kind", ["deleted"])[0]
    return value if value in ("all", "deleted", "edited") else "deleted"


_LAST_EDIT_SQL = "(SELECT MAX(e.date) FROM edits e WHERE e.chat_id = m.chat_id AND e.msg_id = m.msg_id)"


def _event_date_expr(kind: str, *, use_deleted_at: bool = True) -> str:
    if kind == "deleted":
        return "COALESCE(m.deleted_at, m.date)" if use_deleted_at else "m.date"
    if kind == "edited":
        return f"COALESCE({_LAST_EDIT_SQL}, m.date)"
    if use_deleted_at:
        return f"MAX(COALESCE(m.deleted_at, 0), COALESCE({_LAST_EDIT_SQL}, 0), CASE WHEN m.deleted_at IS NULL AND {_LAST_EDIT_SQL} IS NULL THEN m.date ELSE 0 END)"
    return f"COALESCE({_LAST_EDIT_SQL}, m.date)"


def _order_by(query: dict, *, use_deleted_at: bool = True) -> str:
    expr = _event_date_expr(_kind(query), use_deleted_at=use_deleted_at)
    return f"{expr} DESC, m.date DESC, m.msg_id DESC"


def _is_missing_column(exc: sqlite3.OperationalError) -> bool:
    text = str(exc)
    return "deleted_at" in text or "sender_is_owner" in text


def _scope(
    query: dict,
    *,
    with_filters: bool,
    use_deleted_at: bool = True,
    use_sender_is_owner: bool = True,
) -> tuple[str, list]:
    """WHERE clause for the chosen kind and date range; with_filters adds chat/sender/media/search.

    Facets (the dropdown contents) use the kind and date range only, so the
    dropdowns stay stable while the user narrows the list with them.
    """
    edited = "EXISTS (SELECT 1 FROM edits e WHERE e.chat_id = m.chat_id AND e.msg_id = m.msg_id)"
    conditions = {"deleted": "m.deleted = 1", "edited": edited, "all": f"(m.deleted = 1 OR {edited})"}
    kind = _kind(query)
    where = [conditions[kind]]
    params: list = []

    date_expr = _event_date_expr(kind, use_deleted_at=use_deleted_at)
    date_from, date_to = _int_param(query, "from"), _int_param(query, "to")
    if date_from is not None:
        where.append(f"{date_expr} >= ?")
        params.append(date_from)
    if date_to is not None:
        where.append(f"{date_expr} < ?")
        params.append(date_to)
    if not with_filters:
        return " AND ".join(where), params

    chat = _int_param(query, "chat")
    if chat is not None:
        where.append("m.chat_id = ?")
        params.append(chat)
    sender = query.get("sender", [""])[0]
    if sender:
        where.append("m.sender_name = ?")
        params.append(sender)
    if query.get("owner", [""])[0] == "1":
        if use_sender_is_owner:
            where.append(
                "(m.sender_is_owner = 1 OR (m.is_channel = 1 AND (m.sender_id IS NULL OR m.sender_id = m.chat_id)))"
            )
        else:
            where.append("(m.is_channel = 1 AND (m.sender_id IS NULL OR m.sender_id = m.chat_id))")
    media = query.get("media", [""])[0]
    if media == "none":
        where.append("m.media_type IS NULL")
    elif media:
        where.append("m.media_type = ?")
        params.append(media)
    text = query.get("q", [""])[0]
    if text:
        where.append("(m.text LIKE ? ESCAPE '\\' OR m.sender_name LIKE ? ESCAPE '\\' OR m.chat_title LIKE ? ESCAPE '\\')")
        params += [_like(text)] * 3
    return " AND ".join(where), params


class SelectionChanged(Exception):
    pass


def _delete_scope(payload: dict) -> tuple[str, dict, list | None]:
    filters = payload.get("filters")
    if not isinstance(filters, dict) or not isinstance(filters.get("db"), str):
        raise ValueError("Не выбрана база журнала.")
    if filters.get("kind") not in ("all", "edited", "deleted"):
        raise ValueError("Не выбран тип события.")
    if not {"chat", "sender", "media", "q"} <= filters.keys():
        raise ValueError("Неполный набор фильтров.")
    for key, value in filters.items():
        if key in ("chat", "from", "to") and value != "":
            if type(value) not in (str, int) or not re.fullmatch(r"-?[0-9]+", str(value)):
                raise ValueError("Некорректный числовой фильтр.")
            if not -(2**63) <= int(value) < 2**63:
                raise ValueError("Числовой фильтр вне диапазона.")
        elif key == "owner":
            if value not in ("", "1"):
                raise ValueError("Некорректный фильтр владельцев.")
        elif key not in ("db", "kind", "chat", "sender", "media", "q") or not isinstance(value, str):
            raise ValueError("Некорректный фильтр.")
    query = {key: [str(value)] for key, value in filters.items()}
    if payload.get("mode") == "matching" and "keys" not in payload:
        return filters["db"], query, None
    keys = payload.get("keys")
    if payload.get("mode") != "selected" or not isinstance(keys, list) or not keys:
        raise ValueError("Выберите сообщения для удаления.")
    for pair in keys:
        if not isinstance(pair, list) or len(pair) != 2 or not all(type(n) is int and -(2**63) <= n < 2**63 for n in pair):
            raise ValueError("Некорректный идентификатор сообщения.")
    return filters["db"], query, keys


def _delete_messages(
    conn: sqlite3.Connection,
    query: dict,
    keys: list | None,
    fingerprint: str | None,
    *,
    use_deleted_at: bool = True,
    use_sender_is_owner: bool = True,
) -> dict:
    where, params = _scope(
        query,
        with_filters=True,
        use_deleted_at=use_deleted_at,
        use_sender_is_owner=use_sender_is_owner,
    )
    try:
        with conn:
            # Freeze the candidate keys before deleting edits, which are themselves a filter.
            conn.execute("BEGIN" if fingerprint is None else "BEGIN IMMEDIATE")
            if keys is not None:
                conn.execute("CREATE TEMP TABLE picked(chat_id INTEGER, msg_id INTEGER, PRIMARY KEY(chat_id,msg_id)) WITHOUT ROWID")
                conn.executemany("INSERT OR IGNORE INTO picked VALUES (?,?)", keys)
                where += " AND (m.chat_id,m.msg_id) IN (SELECT chat_id,msg_id FROM picked)"
            conn.execute(f"CREATE TEMP TABLE targets AS SELECT m.chat_id,m.msg_id FROM messages m WHERE {where}", params)
            digest = hashlib.sha256()
            count = 0
            for chat, msg in conn.execute("SELECT chat_id,msg_id FROM targets ORDER BY chat_id,msg_id"):
                digest.update(f"{chat}:{msg};".encode("ascii"))
                count += 1
            signature = digest.hexdigest()
            if fingerprint is not None:
                if fingerprint != signature:
                    raise SelectionChanged
                for table in ("edits", "messages"):
                    conn.execute(f"DELETE FROM {table} WHERE (chat_id,msg_id) IN (SELECT chat_id,msg_id FROM targets)")
    except sqlite3.OperationalError as exc:
        if (use_deleted_at or use_sender_is_owner) and _is_missing_column(exc):
            return _delete_messages(
                conn, query, keys, fingerprint, use_deleted_at=False, use_sender_is_owner=False
            )
        raise
    return {"count": count, "fingerprint": signature}


class ViewerHandler(BaseHTTPRequestHandler):
    databases: dict[str, Path] = {}
    labels: dict[str, str] = {}
    token: str = ""

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _connect(self, name: str, *, writable: bool = False) -> sqlite3.Connection | None:
        path = self.databases.get(name)
        if path is None:
            return None
        mode = "rw" if writable else "ro"
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if urlparse(self.path).path == "/media":
            self.send_header("Content-Security-Policy", "sandbox")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict, status: int = 200) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _authorized(self, query: dict) -> tuple[bool, dict | None]:
        if not self.token:
            return True, None
        cookie = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        supplied = cookie["viewer_token"].value if "viewer_token" in cookie else ""
        if hmac.compare_digest(supplied, self.token):
            return True, None
        supplied = query.get("token", [""])[0]
        if hmac.compare_digest(supplied, self.token):
            return True, {"Set-Cookie": f"viewer_token={self.token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000"}
        return False, None

    def do_POST(self) -> None:
        action = self.path
        if action not in ("/api/delete/preview", "/api/delete/confirm"):
            self._json({"error": "Неизвестный запрос."}, 404)
            return
        if not self._authorized({})[0]:
            self._json({"error": "Требуется вход."}, 401)
            return
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if ((origin and origin not in (f"http://{host}", f"https://{host}"))
                or self.headers.get("Sec-Fetch-Site") == "cross-site"
                or (not self.token and host.split(":")[0].lower() not in ("localhost", "127.0.0.1"))):
            self._json({"error": "Откройте панель в своём браузере."}, 403)
            return
        if self.headers.get_content_type() != "application/json":
            self._json({"error": "Ожидается JSON."}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8 * 1024 * 1024:
                raise ValueError("Некорректный размер запроса.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Некорректный запрос.")
            db, query, keys = _delete_scope(payload)
            confirm = action.endswith("/confirm")
            fingerprint = payload.get("fingerprint") if confirm else None
            if confirm and (not isinstance(fingerprint, str) or len(fingerprint) != 64):
                raise ValueError("Сначала подтвердите набор записей.")
            conn = self._connect(db, writable=confirm)
            if conn is None:
                raise ValueError("Неизвестная база журнала.")
            with closing(conn):
                result = _delete_messages(conn, query, keys, fingerprint)
        except ValueError:
            self._json({"error": "Не удалось проверить параметры удаления."}, 400)
            return
        except SelectionChanged:
            self._json({"error": "Список изменился. Проверьте количество и подтвердите удаление ещё раз."}, 409)
            return
        except sqlite3.Error:
            self._json({"error": "База недоступна для операции. Проверьте права доступа и повторите попытку."}, 503)
            return
        self._json(result)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        ok, cookie_header = self._authorized(query)
        if not ok:
            self._send(401, "Нужен токен: откройте /?token=...".encode(), "text/plain; charset=utf-8")
            return
        if url.path == "/":
            self._send(200, PAGE.encode(), "text/html; charset=utf-8", cookie_header)
        elif url.path == "/api/dbs":
            self._json({"dbs": [{"id": name, "label": self.labels.get(name, name)} for name in self.databases]})
        elif url.path == "/api/facets":
            self._facets(query)
        elif url.path == "/api/messages":
            self._messages(query)
        elif url.path == "/media":
            self._media(query)
        elif url.path == "/preview":
            self._preview(query)
        else:
            self._send(404, b"not found", "text/plain")

    def _facets(self, query: dict) -> None:
        conn = self._connect(query.get("db", [""])[0])
        if conn is None:
            self._json({"chats": [], "senders": [], "media": [], "text_only": 0})
            return
        with closing(conn):
            for use_deleted_at in (True, False):
                where, params = _scope(query, with_filters=False, use_deleted_at=use_deleted_at)
                base = f"FROM messages m WHERE {where}"
                try:
                    with conn:
                        chats = conn.execute(
                            f"SELECT m.chat_id, COALESCE(MAX(m.chat_title), CAST(m.chat_id AS TEXT)) AS title, COUNT(*) AS count "
                            f"{base} GROUP BY m.chat_id ORDER BY count DESC", params).fetchall()
                        senders = conn.execute(
                            f"SELECT m.sender_name AS name, COUNT(*) AS count {base} AND m.sender_name IS NOT NULL "
                            f"GROUP BY m.sender_name ORDER BY count DESC LIMIT 300", params).fetchall()
                        media = conn.execute(
                            f"SELECT m.media_type AS type, COUNT(*) AS count {base} AND m.media_type IS NOT NULL "
                            f"GROUP BY m.media_type ORDER BY count DESC", params).fetchall()
                        text_only = conn.execute(f"SELECT COUNT(*) {base} AND m.media_type IS NULL", params).fetchone()[0]
                    break
                except sqlite3.OperationalError as exc:
                    if not (use_deleted_at and _is_missing_column(exc)):
                        raise
        self._json({
            "chats": [dict(r) for r in chats], "senders": [dict(r) for r in senders],
            "media": [dict(r) for r in media], "text_only": text_only,
        })

    def _messages(self, query: dict) -> None:
        db_name = query.get("db", [""])[0]
        conn = self._connect(db_name)
        if conn is None:
            self._json({"items": [], "has_more": False, "total": 0})
            return
        offset = max(_int_param(query, "offset") or 0, 0)
        with closing(conn):
            for use_new_cols in (True, False):
                where, params = _scope(
                    query,
                    with_filters=True,
                    use_deleted_at=use_new_cols,
                    use_sender_is_owner=use_new_cols,
                )
                order = _order_by(query, use_deleted_at=use_new_cols)
                try:
                    with conn:
                        total = conn.execute(f"SELECT COUNT(*) FROM messages m WHERE {where}", params).fetchone()[0] if offset == 0 else None
                        rows = conn.execute(
                            f"SELECT m.* FROM messages m WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                            (*params, PAGE_SIZE + 1, offset),
                        ).fetchall()
                        page = rows[:PAGE_SIZE]
                        edits = self._page_edits(conn, page)
                        items = [self._item(db_name, row, edits.get((row["chat_id"], row["msg_id"]), []))
                                 for row in page]
                    break
                except sqlite3.OperationalError as exc:
                    if not (use_new_cols and _is_missing_column(exc)):
                        raise
        payload = {"items": items, "has_more": len(rows) > PAGE_SIZE}
        if total is not None:
            payload["total"] = total
        self._json(payload)

    @staticmethod
    def _page_edits(conn: sqlite3.Connection, page: list[sqlite3.Row]) -> dict[tuple[int, int], list[dict]]:
        histories: dict[tuple[int, int], list[dict]] = {}
        if not page:
            return histories
        placeholders = ", ".join(["(?, ?)"] * len(page))
        keys = [value for row in page for value in (row["chat_id"], row["msg_id"])]
        for chat, msg, old, new, date in conn.execute(
            f"WITH page(chat_id, msg_id) AS (VALUES {placeholders}) "
            "SELECT e.chat_id, e.msg_id, e.old_text, e.new_text, e.date "
            "FROM page JOIN edits e USING (chat_id, msg_id) ORDER BY e.date, e.rowid",
            keys,
        ):
            histories.setdefault((chat, msg), []).append({"old_text": old, "new_text": new, "date": date})
        return histories

    def _item(self, db_name: str, row: sqlite3.Row, edits: list[dict]) -> dict:
        media_url, media_mime, preview_url = None, None, None
        if row["media_path"] and self._media_file(row["media_path"]):
            query = urlencode({"db": db_name, "chat": row["chat_id"], "msg": row["msg_id"]})
            media_url = f"/media?{query}"
            media_mime = mimetypes.guess_type(row["media_path"])[0]
            if media_mime and media_mime.startswith("video/"):
                preview_url = f"/preview?{query}"
        keys = set(row.keys())
        is_channel = bool(row["is_channel"]) if "is_channel" in keys else False
        is_owner = (
            bool(row["sender_is_owner"])
            if "sender_is_owner" in keys and row["sender_is_owner"]
            else bool(is_channel and (row["sender_id"] is None or row["sender_id"] == row["chat_id"]))
        )
        return {
            "chat_id": row["chat_id"], "msg_id": row["msg_id"], "chat_title": row["chat_title"],
            "sender_id": row["sender_id"], "sender_name": row["sender_name"],
            # The bot adds this column on start; an older database may not have it yet.
            "sender_username": row["sender_username"] if "sender_username" in keys else None,
            "is_owner": is_owner,
            "text": row["text"], "media_type": row["media_type"],
            "media_url": media_url, "media_mime": media_mime, "preview_url": preview_url,
            "date": row["date"],
            "deleted": bool(row["deleted"]),
            "deleted_at": row["deleted_at"] if "deleted_at" in keys else None,
            "edits": edits,
        }

    @staticmethod
    def _media_file(relative: str) -> Path | None:
        """Resolve a stored media path, refusing anything outside the project folder."""
        candidate = (BASE_DIR / relative).resolve()
        if BASE_DIR in candidate.parents and candidate.is_file():
            return candidate
        return None

    def _attachment(self, query: dict) -> Path | None:
        chat, msg = _int_param(query, "chat"), _int_param(query, "msg")
        if chat is None or msg is None:
            return None
        conn = self._connect(query.get("db", [""])[0])
        if conn is None:
            return None
        with closing(conn):
            row = conn.execute("SELECT media_path FROM messages WHERE chat_id = ? AND msg_id = ?", (chat, msg)).fetchone()
        return self._media_file(row["media_path"]) if row and row["media_path"] else None

    def _media(self, query: dict) -> None:
        path = self._attachment(query)
        if path is None:
            self._send(404, b"not found", "text/plain")
            return
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        data = path.read_bytes()
        # Browsers only let the user seek a video when the server answers Range requests.
        span = parse_range(self.headers.get("Range"), len(data))
        if span is None:
            self._send(200, data, mime, {"Accept-Ranges": "bytes"})
            return
        start, end = span
        self._send(206, data[start:end + 1], mime,
                   {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{len(data)}"})

    def _preview(self, query: dict) -> None:
        path = self._attachment(query)
        mime = mimetypes.guess_type(path.name)[0] if path else None
        if path and mime and mime.startswith("video/"):
            try:
                stat = path.stat()
            except OSError:
                pass
            else:
                frame = _video_preview(path, stat.st_size, stat.st_mtime_ns)
                if frame:
                    self._send(200, frame, "image/jpeg")
                    return
        self._send(404, b"not found", "text/plain")


def main() -> None:
    parser = argparse.ArgumentParser(description="Веб-просмотр удалённых и изменённых сообщений.")
    parser.add_argument(
        "--db", action="append", metavar="ФАЙЛ[=НАЗВАНИЕ]",
        help="Файл БД и, через =, название в списке (можно несколько раз). По умолчанию все *.db в data/.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Адрес (по умолчанию только localhost)")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    specs = [spec.partition("=") for spec in args.db] if args.db else [(str(p), "", "") for p in sorted((BASE_DIR / "data").glob("*.db"))]
    paths = [(Path(path).resolve(), label) for path, _, label in specs]
    entries = [(os.path.relpath(path, BASE_DIR), path, label) for path, label in paths if path.is_file()]
    ViewerHandler.databases = {key: path for key, path, _ in entries}
    ViewerHandler.labels = {key: label for key, _, label in entries if label}
    if not ViewerHandler.databases:
        raise SystemExit("Не найдено ни одной базы данных (*.db)")
    ViewerHandler.token = os.environ.get("VIEWER_TOKEN", "")
    if args.host not in ("127.0.0.1", "localhost") and not ViewerHandler.token:
        raise SystemExit("Для доступа не с localhost задайте VIEWER_TOKEN")

    print(f"Базы: {', '.join(ViewerHandler.databases)}\nhttp://{args.host}:{args.port}/")
    ThreadingHTTPServer((args.host, args.port), ViewerHandler).serve_forever()


if __name__ == "__main__":
    main()
