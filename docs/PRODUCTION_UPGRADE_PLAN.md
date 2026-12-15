# Music, media library and video production upgrade: audit and plan

Status: all six phases done (2026-12-13).

## Progress

- **Phase 1 – Music library and licences: done.**
  - Tables `library_assets`, `asset_tags` and `asset_usage` (migration `008_library_assets`); older library music rows in `media_assets` are moved across automatically.
  - Files are stored under `content/library/music/<category>/`, with licence proofs under `content/library/licences/`. The whole folder is ignored by Git.
  - Services: `services/music_library_service.py` (same function names as before, now with categories, proof, favourites, usage history and least-recently-used rotation) and `services/music_sources_service.py` (Openverse search and download; licence re-checked on the server; CC0, CC BY and Public Domain only; retries and rate-limit messages).
  - API: `api/routes_library.py`. Page: **Media Library** (`/media`): category filter, your tracks with preview, favourite, category, licence proof and usage, remove (asks again if the track was used); licensed search with preview and Add; import for YouTube Audio Library and bought tracks.
  - Settings → Music keeps the on/off and volume settings and links to the Media Library for tracks.
  - Each finished render records which track it used.
  - The library starts empty: tracks are added only when you press Add or Import.
  - Search tried live for every category: corporate has the fewest licensed results (13); the others have 39 to 300+.
- **Phase 2 – Media library for pictures and clips: done.**
  - Migration `009_library_media` adds `thumb_path`, `phash` and `duplicate_of` to `library_assets`.
  - `services/media_library_service.py`: 10 categories; files under `content/library/images|videos/<category>/`, previews under `content/library/thumbnails/`, licence proofs under `content/library/licences/`. Pictures larger than 4K are scaled down; size, shape, length and a 64-bit picture hash are stored. Exact copies are refused; near-copies (resized or recompressed) are marked "Duplicate?" until you say they're different. Small pictures are flagged as soft for 1080p. "Delete unused" removes only items no video uses and never favourites, after showing how many.
  - `services/media_sources_service.py`: Openverse large photographs (CC0, CC BY, Public Domain; share-alike left out) with no key; Pexels and Pixabay photos and clips once `PEXELS_API_KEY` or `PIXABAY_API_KEY` is set (Pexels clips are taken near 1080p). Every download re-reads the item from the provider by id. Retries and rate-limit messages.
  - Live check: every category returns 24–36 CC0 photos per page, almost all 1920 px or larger (mostly StockSnap).
  - API: `/api/library/media…` in `api/routes_library.py`. Page: Media Library now has **Music · Pictures · Clips** tabs with search, category, shape, size, length, favourites, unused and duplicate filters; detail view with preview player, licence, tags, category, usage and remove.
  - Usage per video and scene is recorded by `record_media_usage`; Phase 3 calls it when it assigns visuals to scenes.
- **Phase 3 – Scene and visual selection: done.**
  - `services/scene_selection_service.py`: scene keywords come from Gemini's stock keywords (or the local fallback), plus the narration's English words. Library items are ranked by keyword match in title and tags, category, shape, resolution, clip vs picture, favourite and how recently they were used.
  - Order per scene (`acquire_scene_visual`): your library → Pexels/Pixabay (with a key) → Openverse photographs (no key; CC0, CC BY, Public Domain; must share a keyword with the scene) → AI pictures already in your library → a new AI picture → text slide. "Stock" mode never uses AI. "AI pictures" mode reuses AI pictures from the library before making new ones.
  - No library item is used twice in one video (new runs, "New picture" and manual picks all skip items other scenes use). Cached text slides are upgraded when the library has a match.
  - New stock and AI pictures are saved into the library with their licence proof so later videos reuse them. Each scene keeps a copy in its own folder, so removing a library item never breaks a made video.
  - Usage is synced when a video is rendered (`set_video_media_usage`): only the items actually in the video count as used.
  - Music: "Automatic" now ranks licensed tracks by the topic and the scenes' moods (`rank_music_for_idea`), then rotates away from tracks used in the last week.
  - Production page: each scene shows what was searched and why an item was chosen; **Pick from library** lists your library ranked for that scene; the music field says which track Automatic will use and why, with a preview.
  - API: `GET/POST /api/production/{id}/scenes/{n}/library`.
  - Live check (search only, nothing downloaded): Openverse found on-topic CC0 photos for robot arm, server racks, stock market, rocket launch, temple ruins and city skyline, all 2000 px or wider.
- **Phase 4 – Assembly and audio mixing (PyAV): done.**
  - `services/render_motion.py`: frames stream one at a time. Pictures are cover-cropped (never stretched or letterboxed). Camera motion: zoom in, zoom out, pan left, pan right, Ken Burns or none, with eased starts and stops and sub-pixel crop boxes (no 1-pixel stepping). Styles: Calm (default, about 8 % zoom), Lively, Still.
  - Transitions centred on each cut, so the length and voice sync don't change: crossfade (default), fade through black, cut. The video fades in from black (0.3 s) and out to black (0.6 s).
  - Stock clips: cover-cropped (they were letterboxed), played at real speed at any frame rate (they used to play every decoded frame, so 30 and 60 fps clips ran slow), looped if shorter than the scene, file released when the scene ends.
  - Size: Shorts 1080 × 1920; long-form 1920 × 1080, or 1280 × 720 when most sources are smaller than Full HD. Scenes whose source must be enlarged more than 1.5× are listed as "soft" (today's FLUX pictures are 1024 × 1024, so 1.9× for a Short).
  - Captions: the existing word-by-word highlighted captions stay (Shorts at 68 % height, above YouTube's buttons; long-form in the lower third).
  - `services/audio_master.py`: voice volume, music volume, ducking under speech, 1 s music fade-in, music continues 2 s after the last word while fading out (the last picture holds), loudness levelled to −14 LUFS (BS.1770-4 meter, checked against the −3.01 LUFS reference tone) and a −1 dBTP true-peak limiter (4× oversampled). Every render writes `final_audio.json` and `render_report.json`.
  - Production page: Camera motion, Between scenes, Voice and Music volume sliders, **Preview mix (20 s)** with its loudness, and a "Last render" note (size, motion, loudness, soft scenes).
  - Fix: the local API now also trusts the page it served itself on another port (only for 127.0.0.1 / localhost, so DNS-rebinding pages are still refused).
- **Phase 5 – Production Studio page: done.**
  - Timeline under the preview with five rows: time ruler, video (scene thumbnails at their real length), captions (each subtitle line), voice waveform and music waveform. Music is drawn on the same scale as the voice, so the volume slider, the dips under speech and the 2 s tail are visible. 1×, 2×, 4× zoom; clicking any row jumps the video there and selects that scene; a playhead follows playback.
  - Scene panel: camera motion (automatic, zoom in/out, pan left/right, Ken Burns, none), transition into the next scene (automatic, crossfade, fade through black, cut) and length. Length moves the cut with the next scene (the previous one for the last scene), so the total stays the voiceover's length; every scene keeps at least 1 s. Clips have no motion control (they play as filmed).
  - Music: choosing a track shows a player for it; Automatic shows its pick with a player; volume sliders and Preview mix stay. Render progress and the production log were already on the page.
  - API: `GET /api/production/{id}/tracks`, `PATCH /api/production/{id}/scenes/{n}`. Changes are saved to the video's scenes.json and reset the Video Rendering approval; they show after "Create video again" (which reuses the existing pictures).
- **Phase 6 – Quality checks and speed: done.**
  - `services/render_qa.py` checks every finished render before it counts as rendered: licensed file for every scene, no repeated pictures, exact size and shape, no black stretch (sampled every 0.5 s, fade-in/out excluded), picture and sound cover the whole voiceover, captions inside the video, loudness and clipping, and a faded ending. A FAIL keeps the video from being marked as rendered or sent to final approval: the file is renamed `final_failed_checks.mp4`, the reason goes to the activity log and the page lists each check with its fix. WARNs (soft pictures, text slides, missing captions) show but don't block. If the checks themselves can't run, that counts as a FAIL.
  - Speed: still-picture frames are prepared ahead on worker threads (Pillow resizes in parallel), about 5× faster picture preparation (37–39 ms → 7–8 ms a frame, measured back to back). Moving captions to a thread was tried and made renders slower, so it was dropped.
  - Real renders (to the scratch folder, nothing written to the database): #18 Short 1080x1920, 46.8 s, rendered in 25–75 s depending on the laptop's power state, passed with one warning (its AI pictures are 1024 px, so they look soft at 1080x1920). #13 as 16:9: 1280x720 chosen automatically, 71.9 s rendered in 27 s, passed all 8 checks.
  - No long-form video with a voiceover exists yet, so a 5–10 minute render with real pictures hasn't been timed.

## 1. What the studio already has (audit)

| Area | Today | Gap against the spec |
|---|---|---|
| Music library | `services/music_library_service.py`: manual upload with licence, source, credit, mood; licence checks block bad tracks; one track per video picked by `video id % count`. Library is **empty**. | No categories, no catalogue of real tracks, no usage history, no recently-used rotation, no mood detection from the script. |
| Audio mix | `mix_voice_with_music`: music loops to the voice length, ducked under speech, 1 s fade-in, 2 s fade-out, peak limited to 0.98. | No voice volume, no loudness target (LUFS), no mix preview, no clipping report, music ends exactly with the voice (no tail). |
| Scenes | `auto_visuals_service.split_srt_into_scenes` cuts the subtitles into 4–6 s scenes; Gemini adds a visual prompt per scene. | No ranked search, no local library, no "avoid repeats", keywords are a single prompt. |
| Visual sources | Pexels and Pixabay (photos and clips, **both keys not set**), Gemini image, Cloudflare FLUX (**working**), text cards. | No reusable library; every video starts from zero; AI images are used for almost every scene. |
| Database | SQLite through SQLAlchemy (`core/models.py`). `media_assets` holds per-video assets with licence, sha256, provider, attribution. | No categories, tags, favourites, usage history, scene assignments or production settings. |
| Renderer | PyAV works on this PC (FFmpeg is blocked by Windows Device Guard; the studio never runs it unless `FFMPEG_ENABLED`). PyAV path: slow zoom (in/out), subtitle burn-in, stock clips, AAC audio. | **Hard cuts only** (crossfades exist only in the FFmpeg path), no pans, plain one-line subtitles, no safe areas, no black-frame or loudness check on the output. |
| Production page | React page with preview, scenes grid, replace visual, render progress. | No timeline, waveforms, per-scene duration or transition, music choice, or mix preview. |

Two corrections to the spec:

- **Database:** the project uses **SQLite**, not PostgreSQL. I'll keep SQLite (preserving the architecture) and add tables through the existing migration system. Moving to PostgreSQL would be a separate project.
- **Rendering:** FFmpeg stays off. Everything new runs in **PyAV + NumPy + Pillow**, which already renders on this PC without touching Windows security. If rendering fails, the video is marked failed with the reason, never completed.

## 2. Where licensed media can come from (checked today)

| Source | Key needed | What it gives | Licence handling |
|---|---|---|---|
| **Openverse** (WordPress Foundation catalogue) | No | Music (mostly Jamendo, CC BY, full-length MP3) and images (mostly Wikimedia Commons, many ≥ 1920 px) | Every result carries licence, version, licence URL, creator, source page. I'll accept only **CC0, Public Domain Mark and CC BY**. NC (no commercial use), ND (no changes) and BY-SA (share-alike would bind the whole video) are refused. |
| **YouTube Audio Library** | No API | The safest music for YouTube | Manual: you download in YouTube Studio and import with the existing form (licence "YouTube Audio Library"). |
| **Pexels / Pixabay** | Yes (free, not set) | The only realistic source of **stock video footage** | Their own licences; stored per asset. Without one of these keys the library can hold images and AI pictures but no stock clips. |
| **Cloudflare FLUX** | Set | AI pictures when nothing suitable exists | Stored as "AI generated", provider and prompt recorded. |

Honest limits, which will also show in the app:

- CC BY needs a credit line. The studio adds it to the video description automatically.
- Some Jamendo artists register their music with Content ID. The library records the licence proof so a claim can be disputed, but **no track is guaranteed claim-free**. YouTube Audio Library tracks are the lowest-risk choice.
- An API returning a file is not permission. Only the licences listed above are accepted, and each asset keeps its licence URL and source page.

## 3. Storage

Downloads go under `content/library/` (already outside Git), one file per asset, de-duplicated by SHA-256 so the same track or picture is never stored twice:

```
content/library/
  music/<category>/        cinematic, technology, motivational, documentary, suspense, corporate, ambient
  images/<category>/       technology, business, nature, space, science, history, lifestyle, motivation, cities, cinematic
  videos/<category>/
  licences/<asset id>.json the licence record and source metadata saved at download time
```

New tables (SQLite, through the existing migration step):

- `library_assets`: kind (music, image, video), category, title, creator, duration, size, orientation, file, sha256 (unique), provider, external id (unique per provider), source URL, licence type, version and URL, attribution text, downloaded at, favourite.
- `asset_tags`
- `asset_usage` (asset, video, scene, when)
- `scene_assignments` (video, scene number, text, start and end, keywords, chosen asset, motion, transition, locked by user)
- `production_settings` (per video: format preset, music track, voice volume, music volume, ducking, caption style)

## 4. Phases

Each phase ends with tests on a temporary database, a check that the real database was only changed by actions you took, and a short report. Like the last upgrade, I'll wait for "Start Phase N" between phases.

1. **Music library and licences**
   - New tables and storage.
   - A "Find music" search through Openverse (licence-filtered) per category, with **preview before download**. You pick tracks and the studio downloads them; nothing is downloaded without your click.
   - The existing manual import gains a category.
   - Each track gets its duration, licence proof, credit line and usage history.
   - Target: about 20 tracks you approve across the 7 categories, plus any YouTube Audio Library tracks you import.
2. **Media library**
   - A new **Media Library** page with search, category, orientation, duration, resolution and tag filters, previews, favourites, duplicate detection, usage and licence details.
   - "Delete unused" removes only assets no video uses.
   - Sources: Openverse images now; Pexels and Pixabay photos and clips as soon as a key is set; AI pictures saved into the library so they can be reused.
3. **Scene and visual selection**
   - Each scene gets keywords from its sentence (Gemini when available, a keyword fallback when not).
   - Search the local library first, then providers. Rank candidates by keyword match, orientation, resolution and how recently they were used.
   - No asset is used twice in one video. AI images are the last resort.
   - Music is picked from the script's mood and topic, rotating away from recently used tracks.
   - You can replace any scene's visual, or the music, before final approval.
4. **Video assembly and audio mixing (PyAV)**
   - Format presets: Shorts 1080 × 1920 with captions in the safe area; long-form 1920 × 1080, or 1280 × 720 when the sources are too small.
   - Cover-crop, never stretch; low-resolution sources are flagged.
   - Motion: zoom in, zoom out, pan left, pan right, Ken Burns. Transitions: crossfade, fade through black, cut. Calm by default.
   - Word-by-word highlighted captions.
   - Separate voice and music volume, ducking, fade-in and fade-out with a short music tail, loudness normalised to the YouTube level (about −14 LUFS) and a true-peak limit.
   - A "Preview mix" audio clip.
5. **Production Studio page**
   - Preview player, timeline with scene thumbnails, video, subtitle, voice-waveform and music-waveform tracks.
   - Per-scene duration, motion, transition and visual replace; music replace with preview; volume sliders; render progress and production log.
   - Only controls that work.
6. **Quality control and testing**
   - Before a video is marked rendered, check: every scene has a licensed asset whose file exists, aspect ratio and resolution, no black frames (sampled from the finished MP4), audio and subtitles cover the whole voiceover, loudness and clipping, no abrupt ending, no repeated scenes.
   - Failures list what to fix.
   - Then render real videos on this PC, one Short and one long-form, inspect the MP4s, and tune speed. 1080 × 1920 takes longer than today's 720p, so drafts can render at 720p and the final at 1080p.

## 5. What I need from you

- **Approve this plan** and say "Start Phase 1".
- **Music source:** Openverse CC0/CC BY search with your approval per track (recommended), plus importing YouTube Audio Library tracks yourself if you want the lowest Content ID risk.
- **Optional, for stock video footage:** a free Pexels or Pixabay API key in `.env` (`PEXELS_API_KEY` or `PIXABAY_API_KEY`). Without one, scenes use licensed images and AI pictures with motion, not video clips.

## 6. Addition: "Video clips" style (2026-12-14)

Pexels and Pixabay keys couldn't be obtained, so moving footage now also comes from Wikimedia Commons, which needs no key.

- **New visual mode `clips`** ("Video clips" in Production → Create video):
  - the voiceover is cut into 9–16 s scenes, so a 45–60 s Short becomes 3–4 clips;
  - each scene takes your library's clips first, then Pexels/Pixabay clips (only if a key exists), then Wikimedia Commons;
  - a scene with no matching clip falls back to a library picture, an Openverse photo or an AI picture, and is marked "Picture: no matching clip found";
  - switching an existing video to or from clips re-cuts its scenes.
- **Commons rules:**
  - only CC0, CC BY and Public Domain, with no extra restrictions (personality or trademark rights). Share-alike, NC and ND are refused, the same rule as for Openverse pictures;
  - the licence is read again by id before download;
  - news, conflict, violence and adult footage, talks, lectures, logos and trailers are skipped by keyword;
  - a clip must share a keyword with the scene;
  - CC BY credits go into the description's "Media Credits".
- **Conversion:** Commons clips (WebM/OGV) are converted on download to a silent H.264 MP4 of up to 1080p and 90 s with PyAV's bundled codecs (no ffmpeg.exe), then stored once in the Media Library.
- **Playback:** a clip longer than its scene starts 15% in (at least 0.5 s), never so late that it would loop.
- **Tests:** tests/test_video_clips.py.
- **Rate limits:**
  - Commons file downloads are spaced 3 s apart, and Commons' Retry-After is honoured (up to 20 s);
  - once Commons says to slow down, the rest of that run uses the other sources;
  - an optional `WIKIMEDIA_CONTACT` in `.env` is added to the User-Agent, as Wikimedia's robot policy asks.
- **Relevance:** a clip needs a scene keyword in its title or categories. Visualisations, animations, screen recordings and games are skipped, since they often carry on-screen text.
- **Renderer choice (found while testing):**
  - FFmpeg now runs on this PC, and in `RENDER_BACKEND=auto` the main video render had been picking the simple FFmpeg command-line renderer. That renderer letterboxes clips, ignores motion and clip start points, and makes the video about 0.5 s shorter per crossfade, so the quality check fails it.
  - In auto mode the main render now uses the studio's PyAV engine first, with FFmpeg as the fallback.
  - `RENDER_BACKEND=ffmpeg` still forces FFmpeg.
