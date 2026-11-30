"""
Stickman Free — Autonomous Lemo-Opuscar Stick-figure Explainer Video Worker
Runs on GitHub Actions (timeout-minutes: 360 — no premature timeouts):
  1. Connects to Cloud Firestore via Admin SDK + starts live Cancellation Watchdog.
  2. Reads job inputs (title, duration_minutes, voice, aspect_ratio) + user's saved
     NVIDIA NIM API key & selected model from Firestore.
  3. Pass 1 (AI Director): Generates a duration-calibrated narration script via NVIDIA NIM
     using streaming SSE (prevents HTTP idle timeouts on slow reasoning models).
  4. Kokoro TTS (via lemo-opuscar/core/tts/tts.py): Synthesizes WAV per line + exact dur.json.
  5. Pass 2 (Lemo-Opuscar Storyboard Architect): Maps the exact voice timeline onto
     Lemo-Opuscar `stick-explainer` native moves (title_ripple, chain, let_go, rings,
     bar_chart, crowd_grid, phantom_jam, spotlight, whole_shape), headlines, data callouts,
     and synced SFX events.
  6. Builds index.html from stickman_template.html, exports events.json, runs pre-flight
     frame verification, renders full MP4 via lemo-opuscar/core/render/video.mjs, mixes
     Lemo-Opuscar sound palette + SFX + ducked Kokoro VO via stickman_sfx_mixer.py,
     exports .srt subtitles, masters to -14 LUFS via lemo-opuscar/core/render/mux.sh,
     and captures poster.jpg.
  7. Uploads final MP4, poster.jpg, and .srt to Hugging Face Datasets (pearlyoscar/stickman-free)
     and writes direct streaming URLs back to Firestore.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

import firebase_admin
from firebase_admin import credentials, firestore
from huggingface_hub import HfApi
import requests

NIM_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
LIB_DIR = os.environ.get("LIB") or os.path.expanduser("~/lemo-opuscar")
HF_TOKEN = os.environ.get("HF_TOKEN", "").strip()
HF_DATASET_REPO = os.environ.get("HF_DATASET_REPO", "pearlyoscar/stickman-free").strip()
GITHUB_RUN_ID = os.environ.get("GITHUB_RUN_ID", "")

cancel_event = threading.Event()
active_procs_lock = threading.Lock()
active_procs = set()


def iso_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "stickman-video").lower()).strip("-")
    return (s[:48] or "stickman-video")


def init_firestore():
    sa_raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not sa_raw:
        raise RuntimeError("Missing FIREBASE_SERVICE_ACCOUNT environment variable.")
    cred = credentials.Certificate(json.loads(sa_raw))
    firebase_admin.initialize_app(cred)
    return firestore.client()


class JobTracker:
    def __init__(self, db, job_id: str):
        self.ref = db.collection("automations").document(job_id)
        self.logs = []
        self.lock = threading.Lock()
        snap = self.ref.get()
        if snap.exists:
            existing = snap.to_dict().get("logs")
            if isinstance(existing, list):
                self.logs = existing[-80:]

    def update(self, progress=None, milestone=None, status="running", log_line=None, extra=None):
        with self.lock:
            now = iso_now()
            if log_line:
                ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
                entry = f"[{ts}] {log_line}"
                print(entry, flush=True)
                self.logs.append(entry)
                if len(self.logs) > 120:
                    self.logs = self.logs[-120:]
            payload = {"updated_at": now}
            if progress is not None:
                payload["progress"] = int(max(0, min(100, progress)))
            if milestone is not None:
                payload["current_milestone"] = str(milestone)
            if status is not None:
                payload["status"] = str(status)
            if log_line:
                payload["logs"] = self.logs
            if extra:
                payload.update(extra)
            try:
                self.ref.set(payload, merge=True)
            except Exception as exc:
                print(f"[warn] Firestore sync error: {exc}", flush=True)


def kill_active_subprocesses():
    with active_procs_lock:
        for p in list(active_procs):
            try:
                p.terminate()
                p.kill()
            except Exception:
                pass
        active_procs.clear()


def cancellation_watchdog(tracker: JobTracker):
    while not cancel_event.is_set():
        try:
            snap = tracker.ref.get()
            if snap.exists:
                data = snap.to_dict() or {}
                if data.get("cancel_requested") is True or data.get("status") == "cancelled":
                    cancel_event.set()
                    kill_active_subprocesses()
                    tracker.update(
                        milestone="Execution cancelled by user",
                        status="cancelled",
                        log_line="Cancel signal received from frontend. Aborting immediately.",
                    )
                    os._exit(0)
        except Exception:
            pass
        time.sleep(3)


def check_cancel():
    if cancel_event.is_set():
        kill_active_subprocesses()
        sys.exit(0)


def run_cmd(cmd, cwd=None, env=None, on_line=None):
    check_cancel()
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    with active_procs_lock:
        active_procs.add(proc)
    output_lines = []
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            output_lines.append(line)
            if on_line:
                on_line(line)
            else:
                print(line, flush=True)
            if cancel_event.is_set():
                proc.terminate()
                break
        rc = proc.wait()
    finally:
        with active_procs_lock:
            active_procs.discard(proc)
    check_cancel()
    if rc != 0:
        tail = "\n".join(output_lines[-20:])
        raise RuntimeError(f"Command failed (exit {rc}): {' '.join(cmd)}\n{tail}")
    return "\n".join(output_lines)


def call_nvidia_nim(api_key: str, model: str, system_prompt: str, user_prompt: str, tracker: JobTracker, label: str) -> str:
    """
    Calls NVIDIA NIM using SSE streaming (stream=True) with generous per-chunk timeout (600s)
    and automatic exponential-backoff retries so long-thinking / coding models NEVER time out.
    """
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.65,
        "max_tokens": 8192,
        "stream": True,
    }

    last_err = None
    for attempt in range(1, 5):
        check_cancel()
        try:
            tracker.update(log_line=f"[{label}] Calling NVIDIA NIM ({model}) — attempt {attempt}...")
            chunks = []
            last_heartbeat = time.time()
            with requests.post(NIM_CHAT_URL, headers=headers, json=body, stream=True, timeout=(30, 600)) as resp:
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(f"Transient HTTP {resp.status_code}: {resp.text[:300]}")
                if resp.status_code >= 400:
                    raise RuntimeError(f"NVIDIA NIM HTTP {resp.status_code}: {resp.text[:400]}")

                for raw_line in resp.iter_lines(decode_unicode=True):
                    check_cancel()
                    if not raw_line:
                        continue
                    if raw_line.startswith("data:"):
                        data_str = raw_line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            pkt = json.loads(data_str)
                            delta = pkt.get("choices", [{}])[0].get("delta", {})
                            content = delta.get("content")
                            if content:
                                chunks.append(content)
                        except json.JSONDecodeError:
                            continue
                    if time.time() - last_heartbeat > 25:
                        last_heartbeat = time.time()
                        tracker.update(log_line=f"[{label}] Model still generating... ({len(''.join(chunks))} chars)")

            full_text = "".join(chunks).strip()
            if not full_text:
                raise RuntimeError("Empty response from NVIDIA NIM.")
            return full_text
        except Exception as exc:
            last_err = exc
            wait_s = min(60, 8 * attempt)
            tracker.update(log_line=f"[{label}] Attempt {attempt} issue: {str(exc)[:180]}. Retrying in {wait_s}s...")
            for _ in range(wait_s):
                check_cancel()
                time.sleep(1)

    raise RuntimeError(f"NVIDIA NIM failed after 4 attempts ({label}): {last_err}")


def extract_json_object(raw: str) -> dict:
    # Strip <think>...</think> reasoning blocks if the chosen model emits them
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
    # Strip markdown code fences
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start:end + 1]
    return json.loads(cleaned)


def plan_script(api_key: str, model: str, title: str, duration_minutes: float, tracker: JobTracker) -> dict:
    target_seconds = int(round(duration_minutes * 60))
    # Kokoro at 0.94 speed speaks ~2.35 words/sec (~140 words/min) plus 0.65s natural breath pauses
    target_words = max(75, int(round(duration_minutes * 128)))
    num_lines = max(6, int(round(target_seconds / 5.2)))

    sys_prompt = (
        "You are an elite explainer documentary director trained in the Lemo-Opuscar Stick-figure Explainer "
        "method (DIRECTOR.md & styles/stick-explainer/STYLE.md). You write crisp, memorable, high-retention "
        "narration scripts where every sentence paints a visual system, human behavior, or chain reaction. "
        "Hook in the first 3 seconds. No filler clichés, no 'welcome back to my channel', no markdown. "
        "Spell numbers cleanly for TTS when helpful and avoid raw URLs or emojis. "
        "Output ONLY valid JSON matching the exact schema requested."
    )
    user_prompt = f"""Write a complete narration script for a Stick-figure Explainer video titled:
"{title}"

Target runtime: ~{duration_minutes} minute(s) (~{target_seconds} seconds total).
Target total word count: ~{target_words} words across {num_lines} punchy spoken lines.
Each line should be 10 to 20 words so it breathes naturally with Kokoro TTS and clean 2-line subtitles.

Return ONLY a JSON object with this exact structure:
{{
  "title": "{title}",
  "logline": "One crisp sentence capturing the central turn of the video.",
  "accent_meaning": "What the single red-orange accent colour represents throughout this video.",
  "lines": [
    {{
      "id": "v01",
      "text": "Spoken English narration sentence.",
      "beat": "Short director note on the visual idea for this line."
    }}
  ]
}}"""

    raw = call_nvidia_nim(api_key, model, sys_prompt, user_prompt, tracker, "Script Agent")
    data = extract_json_object(raw)
    lines = data.get("lines") or []
    valid_lines = []
    for idx, item in enumerate(lines, start=1):
        txt = re.sub(r"\s+", " ", str(item.get("text", "")).strip())
        if not txt:
            continue
        valid_lines.append({
            "id": f"v{idx:02d}",
            "text": txt,
            "beat": str(item.get("beat", "")).strip(),
        })
    if len(valid_lines) < 3:
        raise RuntimeError("Script Agent produced fewer than 3 valid narration lines.")
    data["lines"] = valid_lines
    return data


def plan_storyboard(api_key: str, model: str, script_data: dict, timed_vo: list, total_dur: float, tracker: JobTracker) -> dict:
    vo_summary = json.dumps(
        [{"id": v["id"], "t0": v["t"], "t1": round(v["t"] + v["d"], 2), "text": v["text"], "beat": v.get("beat", "")} for v in timed_vo],
        indent=2,
    )
    sys_prompt = (
        "You are a Lemo-Opuscar Stick-figure Explainer visual director (styles/stick-explainer/STYLE.md). "
        "You choreograph timed visual scenes using ONLY the native Stick-figure Explainer moves:\n"
        "- 'title_ripple': Row of stick figures on a system line; one accented figure jumps and sends a red ripple across everyone.\n"
        "- 'chain': Stick figures pop up between two ends (left_label -> right_label), clasp hands into one continuous curve, red pulse flows end-to-end, hands lift in a wave.\n"
        "- 'let_go': A chain passes an envelope/message hand-to-hand; one link releases hands and drops it greyed out (failed handover / broken link).\n"
        "- 'rings': Concentric radial rings of stick figures under a fractal log-space pull-back with a right-hand scaling count table (data_rows: [{label, value}]).\n"
        "- 'bar_chart': 3 rows of stick-figure chains comparing lengths/data (data_rows: [{label, sub, value, steps}] where steps is 1..8).\n"
        "- 'crowd_grid': 2D grid of stick figures reacting in contagion rounds with an optional big_stat and stat_label.\n"
        "- 'phantom_jam': 3 stacked time-slice rows of walking/braking/stopped profile figures showing backward ripple.\n"
        "- 'spotlight': Camera pushes onto a single accented figure alongside a bold big_stat + editorial headline.\n"
        "- 'whole_shape': Finale — figures grow around a pale-paper globe until hands close into one shape with centered closing headline.\n\n"
        "Rules:\n"
        "1. Cover the ENTIRE timeline continuously from t0=0.0 to t1=TOTAL_DUR with zero gaps and zero overlaps.\n"
        "2. Aim for 5 to 12 distinct scenes (each 6 to 18 seconds long), varying moves so consecutive scenes never repeat the same move.\n"
        "3. Open with 'title_ripple' or 'chain'. End the final scene with 'whole_shape' or 'spotlight'.\n"
        "4. Keep headlines punchy (3 to 7 words max) and sublines concise (under 10 words).\n"
        "Output ONLY valid JSON."
    )
    user_prompt = f"""Choreograph the Stick-figure Explainer storyboard for:
Title: {script_data['title']}
Accent meaning: {script_data.get('accent_meaning', 'Key turning point')}
Exact total duration: {total_dur:.2f} seconds

Exact Kokoro voiceover timeline:
{vo_summary}

Return ONLY a JSON object:
{{
  "scenes": [
    {{
      "t0": 0.0,
      "t1": 10.5,
      "move": "title_ripple",
      "kicker": "SHORT CATEGORY TAG",
      "headline": "Short Bold Statement.",
      "subline": "Supporting one-line insight.",
      "figure_count": 7,
      "accent_index": 2,
      "left_label": "START",
      "right_label": "END",
      "break_index": 3,
      "big_stat": "82%",
      "stat_label": "of people react",
      "data_rows": [
        {{"label": "Step 1", "sub": "baseline", "value": "6", "steps": 6}}
      ]
    }}
  ]
}}"""

    raw = call_nvidia_nim(api_key, model, sys_prompt, user_prompt, tracker, "Storyboard Agent")
    sb = extract_json_object(raw)
    scenes = sb.get("scenes") or []
    allowed_moves = {"title_ripple", "chain", "let_go", "rings", "bar_chart", "crowd_grid", "phantom_jam", "spotlight", "whole_shape"}

    if not scenes:
        raise RuntimeError("Storyboard Agent returned empty scenes.")

    # Normalize timestamps strictly so there are zero gaps or negative durations
    cleaned = []
    n = len(scenes)
    for i, sc in enumerate(scenes):
        move = str(sc.get("move", "chain")).strip()
        if move not in allowed_moves:
            move = "chain"
        sc_t0 = float(sc.get("t0", (i / n) * total_dur))
        sc_t1 = float(sc.get("t1", ((i + 1) / n) * total_dur))
        cleaned.append({
            "t0": sc_t0,
            "t1": sc_t1,
            "move": move,
            "kicker": str(sc.get("kicker") or f"SCENE {i + 1:02d}")[:42],
            "headline": str(sc.get("headline") or script_data["title"])[:64],
            "subline": str(sc.get("subline") or "")[:90],
            "figure_count": int(sc.get("figure_count") or 7),
            "accent_index": int(sc.get("accent_index") or 0),
            "left_label": str(sc.get("left_label") or "YOU")[:18],
            "right_label": str(sc.get("right_label") or "RESULT")[:18],
            "break_index": int(sc.get("break_index") or 3),
            "big_stat": str(sc.get("big_stat") or "")[:16],
            "stat_label": str(sc.get("stat_label") or "")[:40],
            "data_rows": sc.get("data_rows") if isinstance(sc.get("data_rows"), list) else [],
        })

    # Snap boundaries cleanly: first starts at 0.0, contiguous, last ends at total_dur
    cleaned[0]["t0"] = 0.0
    for i in range(1, len(cleaned)):
        if cleaned[i]["t0"] <= cleaned[i - 1]["t0"] + 2.0:
            cleaned[i]["t0"] = round(cleaned[i - 1]["t0"] + (total_dur / len(cleaned)), 3)
        cleaned[i - 1]["t1"] = cleaned[i]["t0"]
    cleaned[-1]["t1"] = round(total_dur, 3)

    # Guarantee strictly increasing valid windows
    if any(c["t1"] - c["t0"] < 1.5 for c in cleaned):
        step = total_dur / len(cleaned)
        for i, c in enumerate(cleaned):
            c["t0"] = round(i * step, 3)
            c["t1"] = round(total_dur if i == len(cleaned) - 1 else (i + 1) * step, 3)

    return {"scenes": cleaned}


def write_srt(subs: list, out_path: str):
    def fmt(sec):
        ms = int(round(max(0.0, sec) * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    with open(out_path, "w", encoding="utf-8") as f:
        for i, s in enumerate(subs, start=1):
            f.write(f"{i}\n{fmt(s['t0'])} --> {fmt(s['t1'])}\n{s['text']}\n\n")


def main():
    job_id = os.environ.get("JOB_ID", "").strip()
    if not job_id:
        sys.exit("Missing JOB_ID environment variable.")

    db = init_firestore()
    tracker = JobTracker(db, job_id)

    watchdog = threading.Thread(target=cancellation_watchdog, args=(tracker,), daemon=True)
    watchdog.start()

    try:
        tracker.update(
            progress=4,
            milestone="Booting GitHub Actions render node & loading job config...",
            status="running",
            log_line=f"Worker started for job {job_id} (GitHub Run #{GITHUB_RUN_ID or 'local'})",
            extra={"github_run_id": GITHUB_RUN_ID},
        )

        job_snap = db.collection("automations").document(job_id).get()
        if not job_snap.exists:
            raise RuntimeError(f"Job document automations/{job_id} not found.")
        job = job_snap.to_dict() or {}
        uid = job.get("uid", "").strip()
        title = (job.get("title") or "Untitled Stickman Explainer").strip()
        duration_minutes = float(job.get("duration_minutes") or 1.0)
        voice_name = (job.get("voice") or "af_heart").strip()
        aspect_ratio = (job.get("aspect_ratio") or "16:9").strip()
        fps = int(job.get("fps") or 30)

        cfg_snap = db.collection("users").document(uid).collection("settings").document("config").get()
        cfg = cfg_snap.to_dict() if cfg_snap.exists else {}
        api_key = (cfg.get("nvidia_api_key") or "").strip()
        model = (job.get("model") or cfg.get("selected_model") or "").strip()

        if not api_key:
            raise RuntimeError("Missing NVIDIA NIM API Key in Settings. Save your key in the Settings tab first.")
        if not model:
            raise RuntimeError("No NVIDIA NIM model selected. Load models and pick one in the Settings tab.")
        if not HF_TOKEN:
            raise RuntimeError("Missing HF_TOKEN secret in GitHub Actions repository settings.")

        size_arg = "1080x1920" if aspect_ratio == "9:16" else "1920x1080"
        tracker.update(
            progress=8,
            milestone=f"Planning {duration_minutes:g}-min script with {model}...",
            log_line=f"Title: '{title}' | Target: {duration_minutes:g}m | Format: {size_arg}@{fps}fps | Voice: {voice_name}",
        )

        # ---- Pass 1: Script Generation ----
        script_data = plan_script(api_key, model, title, duration_minutes, tracker)
        lines = script_data["lines"]
        preview_text = "\n".join([f"{L['id']}: {L['text']}" for L in lines])
        tracker.update(
            progress=22,
            milestone=f"Script ready ({len(lines)} lines). Synthesizing Kokoro voiceover...",
            log_line=f"Generated {len(lines)} narration lines (~{sum(len(l['text'].split()) for l in lines)} words).",
            extra={"script_preview": preview_text[:4000]},
        )

        # ---- Prepare Lemo-Opuscar Project Folder ----
        work_root = os.path.abspath(os.path.join(os.getcwd(), "build_jobs", job_id))
        os.makedirs(os.path.join(work_root, "voice"), exist_ok=True)
        os.makedirs(os.path.join(work_root, "fonts"), exist_ok=True)
        os.makedirs(os.path.join(work_root, "out"), exist_ok=True)

        # Download self-hosted OFL Jost font (per styles/stick-explainer/STYLE.md §4)
        jost_path = os.path.join(work_root, "fonts", "Jost.ttf")
        if not os.path.exists(jost_path):
            r = requests.get(
                "https://raw.githubusercontent.com/google/fonts/main/ofl/jost/Jost%5Bwght%5D.ttf",
                timeout=60,
            )
            r.raise_for_status()
            with open(jost_path, "wb") as jf:
                jf.write(r.content)

        # ---- Pass 2: Kokoro Offline TTS via lemo-opuscar/core/tts/tts.py ----
        lines_json_path = os.path.join(work_root, "voice", "lines.json")
        tts_payload = [{"id": L["id"], "text": L["text"], "voice": voice_name, "speed": 0.94, "lang": "en-us"} for L in lines]
        with open(lines_json_path, "w", encoding="utf-8") as f:
            json.dump(tts_payload, f, indent=2)

        lemo_py = os.path.join(LIB_DIR, ".venv", "bin", "python")
        if not os.path.exists(lemo_py):
            lemo_py = sys.executable

        run_cmd(
            [lemo_py, os.path.join(LIB_DIR, "core", "tts", "tts.py"), lines_json_path, os.path.join(work_root, "voice")],
            cwd=LIB_DIR,
            on_line=lambda ln: print(f"[kokoro] {ln}", flush=True),
        )

        dur_map = json.load(open(os.path.join(work_root, "voice", "dur.json"), encoding="utf-8"))
        cursor = 0.85
        timed_vo = []
        subs = []
        for L in lines:
            d = float(dur_map.get(L["id"], 3.0))
            timed_vo.append({"id": L["id"], "t": round(cursor, 3), "d": round(d, 3), "text": L["text"], "beat": L.get("beat", "")})
            subs.append({
                "id": L["id"],
                "t0": round(max(0.0, cursor - 0.15), 3),
                "t1": round(cursor + d + 0.30, 3),
                "text": L["text"],
            })
            cursor += d + 0.65
        total_dur = round(cursor + 2.2, 2)

        tracker.update(
            progress=36,
            milestone=f"Kokoro voiceover synthesized ({total_dur:.1f}s). Designing Lemo-Opuscar stickman storyboard...",
            log_line=f"Kokoro TTS finished: {len(timed_vo)} clips, total film length {total_dur:.1f}s.",
        )

        # ---- Pass 3: Lemo-Opuscar Stickman Storyboard Choreography ----
        storyboard = plan_storyboard(api_key, model, script_data, timed_vo, total_dur, tracker)
        full_sb = {
            "title": title,
            "dur": total_dur,
            "vo": [{"id": v["id"], "t": v["t"], "d": v["d"]} for v in timed_vo],
            "subs": subs,
            "scenes": storyboard["scenes"],
        }
        with open(os.path.join(work_root, "storyboard.json"), "w", encoding="utf-8") as f:
            json.dump(full_sb, f, indent=2)

        template_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stickman_template.html")
        html_src = open(template_path, encoding="utf-8").read()
        injected = html_src.replace("/*__STORYBOARD_JSON__*/null", json.dumps(full_sb))
        with open(os.path.join(work_root, "index.html"), "w", encoding="utf-8") as f:
            f.write(injected)

        tracker.update(
            progress=48,
            milestone=f"Choreographed {len(storyboard['scenes'])} stickman scenes. Exporting sound cues & verifying frames...",
            log_line=f"Scenes: {', '.join(s['move'] for s in storyboard['scenes'])}",
        )

        # ---- Export window.EV + Pre-flight Still Check ----
        run_cmd(["node", "core/render/events.mjs", work_root, "--size", size_arg], cwd=LIB_DIR)
        run_cmd(["node", "core/render/still.mjs", work_root, "1.5", str(round(total_dur * 0.5, 2)), "--size", size_arg], cwd=LIB_DIR)

        tracker.update(
            progress=55,
            milestone=f"Rendering {total_dur:.1f}s stickman animation ({size_arg} @ {fps}fps)...",
            log_line="Pre-flight frame verification passed. Launching headless Chromium frame capture...",
        )

        # ---- Full Frame-by-Frame Render via lemo-opuscar/core/render/video.mjs ----
        video_raw = os.path.join(work_root, "out", "video.mp4")
        last_pct_push = [55]

        def on_render_line(line):
            print(f"[render] {line}", flush=True)
            m = re.search(r"(\d+(?:\.\d+)?)%", line)
            if m:
                pct = float(m.group(1))
                mapped = int(55 + (pct / 100.0) * 27)
                if mapped >= last_pct_push[0] + 3:
                    last_pct_push[0] = mapped
                    tracker.update(
                        progress=mapped,
                        milestone=f"Rendering stickman animation frames ({int(pct)}%)...",
                    )

        run_cmd(
            [
                "node",
                "core/render/video.mjs",
                work_root,
                "--fps", str(fps),
                "--workers", "3",
                "--size", size_arg,
                "--out", video_raw,
            ],
            cwd=LIB_DIR,
            on_line=on_render_line,
        )

        # ---- Audio Mix (Lemo-Opuscar SFX + Musical Score + Ducked Kokoro Voice) ----
        tracker.update(
            progress=84,
            milestone="Mixing Lemo-Opuscar sound palette, foley SFX & voiceover...",
            log_line="Synthesizing kalimba/marimba/glockenspiel/harp score + synced foley + voice ducking...",
        )
        mixer_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stickman_sfx_mixer.py")
        mix_env = dict(os.environ)
        mix_env["LIB"] = LIB_DIR
        run_cmd([lemo_py, mixer_script, work_root], cwd=LIB_DIR, env=mix_env)

        srt_path = os.path.join(work_root, "out", "subtitles_en.srt")
        write_srt(subs, srt_path)

        # ---- Broadcast Mastering (-14 LUFS, clean paper grain=0) ----
        tracker.update(
            progress=90,
            milestone="Mastering final MP4 (-14 LUFS loudness normalization)...",
            log_line="Running two-pass loudnorm mux via lemo-opuscar/core/render/mux.sh...",
        )
        slug = slugify(title)
        final_mp4 = os.path.join(work_root, "out", f"{slug}.mp4")
        mix_wav = os.path.join(work_root, "out", "mix.wav")
        run_cmd(
            ["sh", "core/render/mux.sh", video_raw, mix_wav, final_mp4, str(fps), "0"],
            cwd=LIB_DIR,
        )

        # Capture crisp poster thumbnail at ~25% into the film
        poster_jpg = os.path.join(work_root, "out", "poster.jpg")
        poster_ts = min(max(1.5, total_dur * 0.22), max(1.5, total_dur - 1.0))
        run_cmd(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{poster_ts:.2f}", "-i", final_mp4, "-frames:v", "1", "-q:v", "2", poster_jpg],
            cwd=work_root,
        )

        # ---- Upload to Hugging Face Datasets ----
        check_cancel()
        tracker.update(
            progress=95,
            milestone="Uploading final video & poster to Hugging Face Datasets...",
            log_line=f"Uploading artifacts to dataset {HF_DATASET_REPO}...",
        )
        api = HfApi(token=HF_TOKEN)
        api.create_repo(repo_id=HF_DATASET_REPO, repo_type="dataset", exist_ok=True)

        remote_mp4 = f"outputs/{job_id}/{slug}.mp4"
        remote_poster = f"outputs/{job_id}/poster.jpg"
        remote_srt = f"outputs/{job_id}/{slug}.srt"

        api.upload_file(path_or_fileobj=final_mp4, path_in_repo=remote_mp4, repo_id=HF_DATASET_REPO, repo_type="dataset")
        api.upload_file(path_or_fileobj=poster_jpg, path_in_repo=remote_poster, repo_id=HF_DATASET_REPO, repo_type="dataset")
        api.upload_file(path_or_fileobj=srt_path, path_in_repo=remote_srt, repo_id=HF_DATASET_REPO, repo_type="dataset")

        base_url = f"https://huggingface.co/datasets/{HF_DATASET_REPO}/resolve/main"
        asset_url = f"{base_url}/{remote_mp4}"
        poster_url = f"{base_url}/{remote_poster}"
        srt_url = f"{base_url}/{remote_srt}"

        tracker.update(
            progress=100,
            milestone="Video ready! Saved to Hugging Face Datasets.",
            status="completed",
            log_line=f"Completed successfully ({total_dur:.1f}s). Video URL: {asset_url}",
            extra={
                "asset_url": asset_url,
                "poster_url": poster_url,
                "srt_url": srt_url,
                "asset_type": "video",
                "actual_duration_seconds": total_dur,
                "scene_count": len(storyboard["scenes"]),
            },
        )
        shutil.rmtree(work_root, ignore_errors=True)

    except Exception as exc:
        if cancel_event.is_set():
            sys.exit(0)
        err_text = str(exc)
        print(f"[FATAL] {err_text}", file=sys.stderr, flush=True)
        tracker.update(
            milestone=f"Failed: {err_text[:180]}",
            status="failed",
            log_line=f"ERROR: {err_text[:600]}",
            extra={"error": err_text[:1000]},
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
