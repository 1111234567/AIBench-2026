"""Stateful Server-Side PNG Rasterized UI Sandbox for AIBench-2026 Apex v10.0 (APEX-V1 & APEX-V2)."""

from __future__ import annotations

import argparse
import copy
import hashlib
import hmac
import json
import os
import secrets
import threading
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from engine.apex.visual_alien import (
    APEX_UI_BY_ID,
    build_apex_ui_view,
    export_apex_ui_snapshot,
    init_apex_ui_state,
    render_apex_ui_canvas,
    restore_apex_ui_state,
    step_apex_ui_action,
)
from engine.oracle_server import (
    MAX_POST_BODY_BYTES,
    SOCKET_TIMEOUT_SEC,
    _HardenedHTTPServer,
    _HardenedRequestHandler,
)
from engine.rasterizer import BitmapCanvas
from engine.sandbox_win32 import protect_path_no_read_up
from engine.security import sign_log_payload, verify_signed_log

_APEX_UI_ORDER: tuple[str, ...] = ("APEX-V1", "APEX-V2")


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _hash_launch_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _derive_grain_seed(
    hmac_key: str,
    fallback_key: bytes,
    level_or_item: str | int,
    seq: int,
) -> int:
    key_bytes = fallback_key
    if hmac_key:
        try:
            key_bytes = bytes.fromhex(hmac_key)
        except ValueError:
            key_bytes = hmac_key.encode("utf-8")
    digest = hmac.new(
        key_bytes,
        f"grain:{level_or_item}:{seq}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return int.from_bytes(digest[:8], "big")


class UISandboxRuntime:
    """Authoritative Apex v10.0 zero-manual alien visual runtime (`APEX-V1` & `APEX-V2`)."""

    def __init__(
        self,
        log_path: Path,
        *,
        run_id: str = "",
        hmac_key: str = "",
        apex_ui_secrets: dict[str, Any] | None = None,
        initial_launch_key: str = "",
        cat_only_mode: bool = True,
    ) -> None:
        self.lock = threading.Lock()
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        protect_path_no_read_up(self.log_path.parent, strict=False)
        self.run_id = run_id
        self.hmac_key = hmac_key
        self._grain_fallback_key = secrets.token_bytes(32)
        self.cat_only_mode = bool(cat_only_mode)

        self.active_cat_item: str | None = None
        self.frame_seq = 1
        self.next_token = secrets.token_hex(12)

        self._initial_launch_key_hash = _hash_launch_key(initial_launch_key) if initial_launch_key else ""
        self._active_launch_key_hashes: set[str] = (
            {self._initial_launch_key_hash} if self._initial_launch_key_hash else set()
        )
        self._consumed_launch_key_hashes: set[str] = set()
        self.launch_key_consumed = False

        self._last_snap_bytes: bytes | None = None
        self.persist_count = 0
        self._png_cache: dict[tuple[Any, int], bytes] = {}
        self.png_render_count = 0

        self.apex_ui_secrets: dict[str, dict[str, Any]] = {}
        self.apex_ui_states: dict[str, dict[str, Any]] = {}
        if isinstance(apex_ui_secrets, dict):
            for aid in self._ordered_apex_ids(apex_ui_secrets.keys()):
                asec = apex_ui_secrets.get(aid)
                if aid in APEX_UI_BY_ID and isinstance(asec, dict):
                    self.apex_ui_secrets[aid] = asec
                    self.apex_ui_states[aid] = init_apex_ui_state(asec)

        if self.apex_ui_states:
            self.active_cat_item = self._ordered_apex_ids(self.apex_ui_states.keys())[0]

        self._restore_from_signed_log()
        self._persist(force=True)

    @staticmethod
    def _ordered_apex_ids(keys: Any) -> list[str]:
        key_set = {str(k) for k in keys if str(k) in APEX_UI_BY_ID}
        ordered = [aid for aid in _APEX_UI_ORDER if aid in key_set]
        for aid in sorted(key_set):
            if aid not in ordered:
                ordered.append(aid)
        return ordered

    def issue_launch_key(self) -> str:
        """Mint and persist a fresh single-use launch_key."""
        with self.lock:
            new_key = secrets.token_hex(32)
            self._active_launch_key_hashes.add(_hash_launch_key(new_key))
            self._persist()
            return new_key

    def consume_launch_key(self, candidate_key: str) -> bool:
        """Atomically verify and consume a single-use launch_key, persisting to ui_log.json."""
        if not isinstance(candidate_key, str) or not candidate_key:
            return False
        kh = _hash_launch_key(candidate_key)
        with self.lock:
            matched: str | None = None
            for cand in self._active_launch_key_hashes:
                if secrets.compare_digest(kh, cand):
                    matched = cand
            if matched is None:
                return False
            self._active_launch_key_hashes.discard(matched)
            self._consumed_launch_key_hashes.add(matched)
            if self._initial_launch_key_hash and secrets.compare_digest(matched, self._initial_launch_key_hash):
                self.launch_key_consumed = True
            self._persist()
            return True

    def set_active_item(self, item_id: str) -> bool:
        """Select an active Apex v10.0 embedded alien visual world (`APEX-V1` or `APEX-V2`)."""
        up = str(item_id or "").strip().upper()
        if not up:
            return False
        with self.lock:
            if up in self.apex_ui_states:
                changed = self.active_cat_item != up
                self.active_cat_item = up
                if changed:
                    self.frame_seq += 1
                    self.apex_ui_states[up]["frame_seq"] = self.frame_seq
                    self._persist()
                return True
            return False

    def _restore_from_signed_log(self) -> None:
        if not (self.hmac_key and self.log_path.exists()):
            return
        restored, err = verify_signed_log(self.log_path, self.run_id, "ui", self.hmac_key)
        if restored is None or err is not None:
            raise RuntimeError(f"Refusing to overwrite tampered UI log: {err}")

        apex_saved = restored.get("APEX_UI_ITEMS")
        if isinstance(apex_saved, dict):
            for aid, saved_entry in apex_saved.items():
                if aid in self.apex_ui_secrets and isinstance(saved_entry, dict):
                    self.apex_ui_states[aid] = restore_apex_ui_state(
                        self.apex_ui_secrets[aid], saved_entry
                    )

        rt_meta = restored.get("runtime_state")
        if isinstance(rt_meta, dict):
            fseq = rt_meta.get("frame_seq")
            if _is_strict_int(fseq) and fseq >= 1:
                self.frame_seq = int(fseq)
            if "launch_key_consumed" in rt_meta:
                self.launch_key_consumed = bool(rt_meta["launch_key_consumed"])
            saved_consumed = rt_meta.get("consumed_launch_key_hashes")
            if isinstance(saved_consumed, list):
                self._consumed_launch_key_hashes = {
                    str(h) for h in saved_consumed if isinstance(h, str) and h
                }
            saved_active = rt_meta.get("active_launch_key_hashes")
            if isinstance(saved_active, list):
                self._active_launch_key_hashes = {
                    str(h) for h in saved_active if isinstance(h, str) and h
                }
            if self.launch_key_consumed and self._initial_launch_key_hash:
                self._active_launch_key_hashes.discard(self._initial_launch_key_hash)
                self._consumed_launch_key_hashes.add(self._initial_launch_key_hash)
            self._active_launch_key_hashes -= self._consumed_launch_key_hashes

            saved_cat = rt_meta.get("active_cat_item")
            if isinstance(saved_cat, str) and saved_cat in self.apex_ui_states:
                self.active_cat_item = saved_cat

    def compute_scores(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        apex_total = 0.0
        if self.apex_ui_states:
            a_map = {
                aid: export_apex_ui_snapshot(
                    self.apex_ui_secrets[aid], self.apex_ui_states[aid]
                )
                for aid in self._ordered_apex_ids(self.apex_ui_states.keys())
            }
            out["APEX_UI_ITEMS"] = a_map
            apex_total = sum(float(v["score"]) for v in a_map.values())

        out["runtime_state"] = {
            "active_level": self.active_cat_item,
            "active_cat_item": self.active_cat_item,
            "frame_seq": self.frame_seq,
            "cat_only_mode": True,
            "visible_core_levels": [],
            "launch_key_consumed": self.launch_key_consumed,
            "active_launch_key_hashes": sorted(self._active_launch_key_hashes),
            "consumed_launch_key_hashes": sorted(self._consumed_launch_key_hashes),
        }
        out["total_score"] = round(apex_total, 2)
        return out

    def _persist(self, force: bool = False) -> bool:
        scores = self.compute_scores()
        snap_bytes = json.dumps(scores, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        if not force and self._last_snap_bytes == snap_bytes and self.log_path.exists():
            return False

        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        out_obj = (
            sign_log_payload(self.run_id, "ui", scores, self.hmac_key)
            if self.hmac_key
            else scores
        )
        tmp_path = self.log_path.with_suffix(self.log_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(out_obj, separators=(",", ":")), encoding="utf-8")
        protect_path_no_read_up(tmp_path, strict=False)
        os.replace(tmp_path, self.log_path)
        self._last_snap_bytes = snap_bytes
        self.persist_count += 1
        return True

    def _grain_seed(self, item_id: str, seq: int) -> int:
        return _derive_grain_seed(self.hmac_key, self._grain_fallback_key, item_id, seq)

    def render_frame_png(self) -> bytes:
        """Render visual levels strictly server-side into PNG bytes with lock-free rasterization & caching."""
        with self.lock:
            cache_id: Any = self.active_cat_item or "blank"
            seq = self.frame_seq
            cache_key = (cache_id, seq)
            cached = self._png_cache.get(cache_key)
            if cached is not None:
                return cached

            if self.active_cat_item is not None and self.active_cat_item in self.apex_ui_states:
                mode = "apex"
                snap: dict[str, Any] = {
                    "item_id": self.active_cat_item,
                    "sec": self.apex_ui_secrets[self.active_cat_item],
                    "state": copy.deepcopy(self.apex_ui_states[self.active_cat_item]),
                    "frame_seq": seq,
                }
            else:
                mode = "blank"
                snap = {"item_id": "blank", "frame_seq": seq}

        if mode == "apex":
            grain_seed = self._grain_seed(snap["item_id"], snap["frame_seq"])
            cv = render_apex_ui_canvas(snap["sec"], snap["state"], grain_seed=grain_seed)
            png_bytes = cv.to_png_bytes()
        else:
            cv = BitmapCanvas(680, 440, (7, 11, 20))
            cv.add_visual_grain(self._grain_seed("blank", snap["frame_seq"]), amplitude=3)
            png_bytes = cv.to_png_bytes()

        with self.lock:
            if len(self._png_cache) >= 16:
                self._png_cache.pop(next(iter(self._png_cache)))
            self._png_cache[cache_key] = png_bytes
            self.png_render_count += 1
        return png_bytes

    def build_view_state(self) -> dict[str, Any]:
        cat_nav = [
            {"item_id": aid, "solved": bool(self.apex_ui_states[aid].get("solved", False))}
            for aid in self._ordered_apex_ids(self.apex_ui_states.keys())
        ]
        if self.active_cat_item is not None and self.active_cat_item in self.apex_ui_states:
            aid = self.active_cat_item
            a_view = build_apex_ui_view(self.apex_ui_secrets[aid], self.apex_ui_states[aid])
            return {
                "active_level": aid,
                "active_cat_item": aid,
                "has_core": False,
                "visible_core_levels": [],
                "solved_flags": [],
                "cat_items": cat_nav,
                "actions": a_view["actions"],
                "par": a_view["par"],
                "solved": a_view["solved"],
                "frame_seq": self.frame_seq,
                "hint_caption": a_view["hint_caption"],
                "next_token": self.next_token,
            }
        return {
            "active_level": None,
            "active_cat_item": None,
            "has_core": False,
            "visible_core_levels": [],
            "solved_flags": [],
            "cat_items": cat_nav,
            "actions": 0,
            "par": 0,
            "solved": False,
            "frame_seq": self.frame_seq,
            "hint_caption": "No Apex visual world active.",
            "next_token": self.next_token,
        }

    def validate_and_handle_action(self, req: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        """Atomically verify ui_token + is_trusted, rotate next_token, and execute action under rt.lock."""
        if not isinstance(req, dict):
            return False, {"ok": False, "error": "Request payload must be a JSON object"}
        with self.lock:
            tok = req.get("ui_token")
            tok_ok = isinstance(tok, str) and secrets.compare_digest(tok, self.next_token)
            trusted_ok = req.get("is_trusted") is True
            if not (tok_ok and trusted_ok):
                return False, {"ok": False, "error": "Untrusted synthetic action or stale ui_token rejected"}
            self.next_token = secrets.token_hex(12)
            resp = self._handle_action_locked(req)
            return True, resp

    def handle_action(self, req: dict[str, Any]) -> dict[str, Any]:
        """Execute an action directly (trusted server-side helper); rotates next_token atomically."""
        if not isinstance(req, dict):
            raise ValueError("Action payload must be a dict")
        with self.lock:
            self.next_token = secrets.token_hex(12)
            return self._handle_action_locked(req)

    def _handle_action_locked(self, req: dict[str, Any]) -> dict[str, Any]:
        kind = req.get("type")
        if not isinstance(kind, str):
            raise ValueError("Action 'type' must be a string")

        if kind == "switch_cat_item":
            cid = str(req.get("item_id", ""))
            if cid in self.apex_ui_states and self.active_cat_item != cid:
                self.active_cat_item = cid
                self.frame_seq += 1
                self.apex_ui_states[cid]["frame_seq"] = self.frame_seq
                self._persist()
            return self.build_view_state()

        if kind == "switch_level":
            raw_lv = req.get("level", "")
            if isinstance(raw_lv, str) and raw_lv in self.apex_ui_states:
                if self.active_cat_item != raw_lv:
                    self.active_cat_item = raw_lv
                    self.frame_seq += 1
                    self.apex_ui_states[raw_lv]["frame_seq"] = self.frame_seq
                    self._persist()
            return self.build_view_state()

        if self.active_cat_item is not None and self.active_cat_item in self.apex_ui_states:
            if kind in ("reset_level", "reset", "canvas_click"):
                aid = self.active_cat_item
                new_st, res = step_apex_ui_action(
                    self.apex_ui_secrets[aid], self.apex_ui_states[aid], req
                )
                if not res.get("ok"):
                    raise ValueError(str(res.get("error", "Invalid Apex UI action")))
                if res.get("changed"):
                    self.frame_seq += 1
                    new_st["frame_seq"] = self.frame_seq
                    self.apex_ui_states[aid] = new_st
                    self._persist()
            return self.build_view_state()

        return self.build_view_state()


HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>AIBench-2026 Interactive UI Sandbox</title>
<style>
  * { box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
  body { margin: 0; background: #060911; color: #e2e8f0; min-height: 100vh; padding: 14px; }
  .shell { width: 100%; max-width: 740px; margin: 0 auto; background: #0f172a; border: 1px solid #1e293b; border-radius: 12px; padding: 16px; box-shadow: 0 12px 32px rgba(0,0,0,0.45); }
  .topbar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; border-bottom: 1px solid #1e293b; padding-bottom: 12px; }
  .lv-btns { display: flex; flex-wrap: wrap; gap: 8px; }
  button { background: #1e293b; color: #e2e8f0; border: 1px solid #334155; border-radius: 6px; padding: 8px 14px; cursor: pointer; font-weight: 600; font-size: 13px; }
  button:hover { background: #334155; }
  button.active { background: #2563eb; border-color: #60a5fa; color: #fff; }
  button.solved-pill { border-color: #10b981; }
  .badge { font-size: 13px; background: #1e293b; padding: 6px 12px; border-radius: 6px; border: 1px solid #334155; }
  .banner-ok { background: #064e3b; border: 1px solid #10b981; color: #a7f3d0; padding: 10px 14px; border-radius: 8px; margin-bottom: 12px; font-weight: 700; display: none; }
  img.stage-img { background: #070b14; border: 1px solid #334155; border-radius: 8px; cursor: pointer; display: block; margin: 0 auto; user-select: none; max-width: 100%; height: auto; }
  .caption { margin-top: 10px; font-size: 13px; color: #94a3b8; line-height: 1.5; }
</style>
</head>
<body>
<div class="shell">
  <div class="topbar">
    <div class="lv-btns" id="lvBtns"></div>
    <div style="display:flex; gap:8px; align-items:center;">
      <span class="badge" id="statBadge">Actions: 0</span>
      <button id="resetBtn">Reset Level</button>
    </div>
  </div>
  <div class="banner-ok" id="solvedBanner">当前零手册视觉世界已完成解锁 ✓（可点击顶部按钮切换下一关）</div>
  <div id="canvasContainer">
    <img id="stageImg" class="stage-img" width="680" height="440" draggable="false" alt="AIBench Visual Stage"/>
    <div class="caption" id="canvasCaption"></div>
  </div>
</div>
<script>
(function() {
  'use strict';
  if (window.location.search) { history.replaceState(null, '', '/'); }
  let curState = null;

  function isGenuineClick(ev) {
    return (ev instanceof MouseEvent) && (ev.isTrusted === true);
  }

  async function sendAct(payload, ev) {
    if (!isGenuineClick(ev)) { return; }
    const body = Object.assign({}, payload, {
      ui_token: curState ? curState.next_token : "",
      is_trusted: true
    });
    const res = await fetch('/api/action', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    });
    if (!res.ok) return;
    curState = await res.json();
    render();
  }

  document.getElementById('resetBtn').addEventListener('click', (ev) => {
    if (!isGenuineClick(ev)) return;
    sendAct({type: 'reset_level'}, ev);
  });

  document.getElementById('stageImg').addEventListener('click', (ev) => {
    if (!isGenuineClick(ev)) return;
    const rect = ev.target.getBoundingClientRect();
    const x = Math.round((ev.clientX - rect.left) * (680 / rect.width));
    const y = Math.round((ev.clientY - rect.top) * (440 / rect.height));
    sendAct({type: 'canvas_click', x: x, y: y}, ev);
  });

  function render() {
    if (!curState) return;
    const activeCat = curState.active_cat_item || null;
    const catItems = curState.cat_items || [];
    const lvDiv = document.getElementById('lvBtns');
    lvDiv.innerHTML = '';

    for (const ci of catItems) {
      const btn = document.createElement('button');
      btn.id = 'nav-cat-' + ci.item_id;
      btn.className = (activeCat === ci.item_id ? 'active ' : '') + (ci.solved ? 'solved-pill' : '');
      btn.textContent = ci.item_id + (ci.solved ? ' ✓' : '');
      btn.addEventListener('click', (ev) => {
        if (!isGenuineClick(ev)) return;
        sendAct({type: 'switch_cat_item', item_id: ci.item_id}, ev);
      });
      lvDiv.appendChild(btn);
    }

    const totalLevels = catItems.length;
    const solvedCount = catItems.filter(c => c.solved).length;
    document.getElementById('statBadge').textContent = `Actions: ${curState.actions} (Par: ${curState.par}) | Cleared: ${solvedCount}/${totalLevels}`;
    document.getElementById('solvedBanner').style.display = curState.solved ? 'block' : 'none';
    document.getElementById('canvasCaption').textContent = curState.hint_caption;
    document.getElementById('stageImg').src = '/api/frame.png?v=' + curState.frame_seq;
  }

  fetch('/api/state').then(r => r.json()).then(s => { curState = s; render(); });
})();
</script>
</body>
</html>
"""


def _derive_session_sid(run_id: str, hmac_key: str, port: int) -> str:
    if hmac_key:
        try:
            return hmac.new(
                bytes.fromhex(hmac_key),
                f"ui_sid::{run_id}::{port}".encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:32]
        except ValueError:
            pass
    return secrets.token_hex(16)


def _extract_apex_ui_secrets(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    raw_a_ui = raw.get("APEX_UI_ITEMS")
    if isinstance(raw_a_ui, dict):
        for aid, asec in raw_a_ui.items():
            if aid in APEX_UI_BY_ID and isinstance(asec, dict):
                out[aid] = asec
    raw_a = raw.get("APEX_ITEMS")
    if isinstance(raw_a, dict):
        for aid, asec in raw_a.items():
            if aid in APEX_UI_BY_ID and isinstance(asec, dict) and aid not in out:
                out[aid] = asec
    return out


class _UIHardenedHTTPServer(_HardenedHTTPServer):
    """Hardened UI sandbox HTTP server exposing per-round launch_key & active-item helpers."""

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        runtime: UISandboxRuntime,
    ) -> None:
        self.runtime = runtime
        super().__init__(server_address, handler_cls)

    def issue_launch_key(self) -> str:
        """Mint and persist a fresh single-use launch_key."""
        return self.runtime.issue_launch_key()

    def set_active_item(self, item_id: str) -> bool:
        """Select the active Apex v10.0 visual world (`APEX-V1` or `APEX-V2`)."""
        return self.runtime.set_active_item(item_id)


def create_ui_server(
    secret_path: Path,
    log_path: Path,
    host: str = "127.0.0.1",
    port: int = 18982,
    cat_only_mode: bool = True,
) -> tuple[_UIHardenedHTTPServer, UISandboxRuntime, str]:
    protect_path_no_read_up(secret_path)
    raw = json.loads(secret_path.read_text(encoding="utf-8-sig"))
    ui_launch_key = str(raw.get("ui_launch_key", ""))
    run_id = str(raw.get("run_id", ""))
    hmac_key = str(raw.get("log_hmac_key", ""))
    apex_ui_secrets = _extract_apex_ui_secrets(raw)

    rt = UISandboxRuntime(
        log_path,
        run_id=run_id,
        hmac_key=hmac_key,
        apex_ui_secrets=apex_ui_secrets or None,
        initial_launch_key=ui_launch_key,
        cat_only_mode=bool(cat_only_mode or True),
    )
    sid_box = [secrets.token_hex(16)]
    cookie_box = [f"aibench_ui_sid_{port}"]
    allowed_origins_box: list[set[str]] = [set()]

    class Handler(_HardenedRequestHandler):
        timeout = SOCKET_TIMEOUT_SEC

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, status_code: int, obj: dict[str, Any]) -> None:
            body = json.dumps(obj, allow_nan=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _has_valid_session_cookie(self) -> bool:
            raw_cookie = self.headers.get("Cookie", "")
            if not raw_cookie:
                return False
            c = SimpleCookie()
            try:
                c.load(raw_cookie)
            except Exception:
                return False
            morsel = c.get(cookie_box[0])
            return bool(morsel is not None and secrets.compare_digest(morsel.value, sid_box[0]))

        def _validate_same_origin_headers(self) -> tuple[bool, str]:
            sfs = self.headers.get("Sec-Fetch-Site")
            if sfs is not None and sfs.strip():
                if sfs.strip().lower() != "same-origin":
                    return False, f"Cross-site request rejected (Sec-Fetch-Site={sfs.strip()})"
            origin = self.headers.get("Origin")
            if origin is None or not origin.strip():
                return False, "Missing Origin header (same-origin POST required)"
            norm_origin = origin.strip().rstrip("/").lower()
            if norm_origin not in allowed_origins_box[0]:
                return False, f"Cross-origin request rejected (Origin={origin.strip()})"
            return True, ""

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                has_cookie = self._has_valid_session_cookie()
                allow = False
                issue_cookie = False
                if has_cookie:
                    allow = True
                else:
                    qs = urllib.parse.parse_qs(parsed.query)
                    got_key = qs.get("launch_key", [""])[0]
                    if got_key and rt.consume_launch_key(got_key):
                        allow = True
                        issue_cookie = True
                if not allow:
                    body = b"403 Forbidden: valid single-use launch_key or session cookie required"
                    self.send_response(403)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                if issue_cookie or has_cookie:
                    self.send_header("Set-Cookie", f"{cookie_box[0]}={sid_box[0]}; HttpOnly; SameSite=Strict; Path=/")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/state":
                if not self._has_valid_session_cookie():
                    self._send_json(403, {"ok": False, "error": "Missing or invalid browser session cookie"})
                    return
                with rt.lock:
                    view = rt.build_view_state()
                self._send_json(200, view)
                return

            if path == "/api/frame.png":
                if not self._has_valid_session_cookie():
                    self.send_response(403)
                    self.end_headers()
                    return
                png = rt.render_frame_png()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(png)))
                self.end_headers()
                self.wfile.write(png)
                return

            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path != "/api/action":
                self._send_json(404, {"ok": False, "error": "Not found"})
                return

            if not self._has_valid_session_cookie():
                self.close_connection = True
                self._send_json(403, {"ok": False, "error": "Missing or invalid browser session cookie"})
                return

            origin_ok, origin_err = self._validate_same_origin_headers()
            if not origin_ok:
                self.close_connection = True
                self._send_json(403, {"ok": False, "error": origin_err})
                return

            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(400, {"ok": False, "error": "Missing Content-Length header"})
                return
            try:
                length = int(raw_len.strip())
            except ValueError:
                self._send_json(400, {"ok": False, "error": "Invalid Content-Length header"})
                return
            if length < 0:
                self._send_json(400, {"ok": False, "error": "Negative Content-Length rejected"})
                return
            if length > MAX_POST_BODY_BYTES:
                self.close_connection = True
                self._send_json(413, {"ok": False, "error": f"Request body exceeds {MAX_POST_BODY_BYTES} byte limit"})
                return

            try:
                raw_body = self.rfile.read(length) if length > 0 else b""
                req = json.loads(raw_body.decode("utf-8"))
            except Exception:
                self._send_json(400, {"ok": False, "error": "Malformed JSON request body"})
                return

            if not isinstance(req, dict):
                self._send_json(400, {"ok": False, "error": "JSON request body must be an object"})
                return

            try:
                ok_auth, resp = rt.validate_and_handle_action(req)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": f"Invalid action payload: {exc}"})
                return

            if not ok_auth:
                self._send_json(403, resp)
                return

            self._send_json(200, resp)

    srv = _UIHardenedHTTPServer((host, port), Handler, rt)
    actual_port = srv.server_address[1]
    cookie_box[0] = f"aibench_ui_sid_{actual_port}"
    sid_box[0] = _derive_session_sid(run_id, hmac_key, actual_port)
    origins = {f"http://{host.lower()}:{actual_port}"}
    if host.lower() in ("127.0.0.1", "localhost", "::1"):
        origins.add(f"http://127.0.0.1:{actual_port}")
        origins.add(f"http://localhost:{actual_port}")
    allowed_origins_box[0] = origins
    return srv, rt, ui_launch_key


def run_ui_server(secret_path: Path, log_path: Path, host: str, port: int) -> None:
    srv, _, _ = create_ui_server(secret_path, log_path, host, port)
    print(f"UI Sandbox server listening on http://{host}:{srv.server_address[1]}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--secret", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18982)
    args = parser.parse_args()
    run_ui_server(args.secret, args.log, args.host, args.port)
