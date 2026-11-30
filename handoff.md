# Stickman Free — Epic Automate Project Handoff

## 1. Project Overview & Modus Operandi
- **Automation Name**: Stickman Free
- **Created**: 2026-11-26
- **Last Modified**: 2026-11-30
- **Modus Operandi**: Epic Automate (GitHub Actions Edition) — Brand-new Firebase Project (Hosting + Firestore + Google Sign-In) + GitHub Actions Compute (`timeout-minutes: 360`) + Lemo-Opuscar `stick-explainer` Engine + Kokoro Offline TTS + Procedural SFX/Score Mixer + Hugging Face Datasets Storage + GitHub Versioning

## 2. Infrastructure & Live Endpoints
- **Firebase Project ID**: `stickman-free` (created under `i.paulebiringa@gmail.com`)
- **Live Frontend URL**: `https://stickman-free.web.app` *(pending final `firebase deploy` after wiring `firebaseConfig` & Admin SDK key)*
- **Authentication**: Firebase Auth — Google Sign-In (Enabled)
- **Firestore Collections**:
  - `/users/{uid}/settings/config` — Persistent cross-device NVIDIA NIM API key, selected model, GitHub Actions bridge config
  - `/users/{uid}/settings/models_cache` — Live NVIDIA NIM `/v1/models` catalog fetched via GitHub Actions
  - `/automations/{jobId}` — Live video job queue, progress (`0..100`), current milestone, live logs, `cancel_requested` watchdog flag, and final Hugging Face video/poster/SRT URLs
- **Compute Server**: GitHub Actions (`.github/workflows/generate-video.yml`, 360-minute max timeout + `.github/workflows/fetch-models.yml`)
- **Animation Engine**: Lemo-Opuscar `stick-explainer` (`worker/stickman_template.html` + `worker/stickman_sfx_mixer.py` + `worker/generate_video.py`)
- **Hugging Face Dataset**: `https://huggingface.co/datasets/pearlyoscar/stickman-free`
- **GitHub Repository**: `https://github.com/Airpyk-98/stickman-free`

## 3. Credentials & Secrets Checklist
| Credential | Status | Configured In | Notes |
|---|---|---|---|
| GitHub PAT (`Airpyk-98`) | 🟢 Connected | Local Env (`GITHUB_TOKEN`) | `repo` + `workflow` scopes verified |
| Hugging Face Token (`pearlyoscar`) | 🟢 Connected | GitHub Secret `HF_TOKEN` | Write access to `pearlyoscar/stickman-free` |
| Firebase Project (`stickman-free`) | 🟡 Provisioned | Firebase Console (`i.paulebiringa@gmail.com`) | Firestore, Google Sign-In, Web App created; awaiting Service Account JSON + Web SDK config |
| GitHub Secret `FIREBASE_SERVICE_ACCOUNT` | 🔴 Pending | GitHub Repo Secrets | Needs Admin SDK JSON downloaded from Firebase Console |

## 4. Current State & Modifications Completed
- [x] Created brand-new Firebase project `stickman-free` under `i.paulebiringa@gmail.com` with Firestore, Google Sign-In, and Web App `Stickman Free Web`.
- [x] Created GitHub repository `Airpyk-98/stickman-free`.
- [x] Created Hugging Face dataset `pearlyoscar/stickman-free`.
- [x] Authored production owner-isolated `firestore.rules` (via `firestore-rules-author`) and `firestore.indexes.json`.
- [x] Built iPhone-native 3-tab frontend (`public/index.html`, `public/styles.css`, `public/app.js`) with Studio, Logs, Settings, Google Sign-In, cross-device Firestore persistence, live progress bar, cancel button, and HTML5 video preview + Copy URL.
- [x] Built autonomous Lemo-Opuscar `stick-explainer` worker (`worker/stickman_template.html`, `worker/stickman_sfx_mixer.py`, `worker/generate_video.py`, `worker/fetch_models.py`).
- [x] Built no-timeout (`360 min`) GitHub Actions workflows (`.github/workflows/generate-video.yml` with FFmpeg 7+ & Lemo-Opuscar + Kokoro cache, `.github/workflows/fetch-models.yml`).
- [x] Configured GitHub Secret `HF_TOKEN`.
- [ ] Populate `FIREBASE_CONFIG` in `public/app.js` from `stickman-free` Project Settings -> General.
- [ ] Download `stickman-free` Admin SDK JSON key -> upload as GitHub Secret `FIREBASE_SERVICE_ACCOUNT`.
- [ ] Deploy `firebase deploy --only hosting,firestore:rules,firestore:indexes --project stickman-free`.

## 5. Instructions for Next Agent
1. Once the `stickman-free` Firebase Admin SDK JSON key is downloaded (e.g. from `https://console.firebase.google.com/project/stickman-free/settings/serviceaccounts/adminsdk`):
   - Upload its contents to GitHub Repo Secret `FIREBASE_SERVICE_ACCOUNT` on `Airpyk-98/stickman-free`.
   - Set `$env:GOOGLE_APPLICATION_CREDENTIALS = "<path-to-key.json>"` and run `firebase apps:sdkconfig web --project stickman-free` to populate `FIREBASE_CONFIG` in `public/app.js`.
   - Run `firebase deploy --only hosting,firestore --project stickman-free`.
   - Commit and push the updated `public/app.js` and `handoff.md` to `Airpyk-98/stickman-free`.
2. In the live web app (`https://stickman-free.web.app`), sign in with Google, open **Settings**, enter your NVIDIA NIM API key + GitHub workflow token (`ghp_...`), tap **Save Key & Load Available Models**, select & save your preferred model, then generate your first stickman video from **Studio**.
