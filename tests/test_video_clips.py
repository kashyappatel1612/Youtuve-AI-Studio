"""Video clips style: Wikimedia Commons clips (licence rules, conversion), longer scenes, clips first.

Temporary database and content folder; every Wikimedia, stock and AI call is mocked.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from core.exceptions import StudioError
from services import auto_visuals_service as av_svc
from services import media_sources_service as ms
from services import render_motion as rm
from services import scene_selection_service as sel
from services.clip_transcode import transcode_to_mp4
from services.media_library_service import add_media_asset, get_media
from tests.test_scene_selection import Base


def _webm(path: Path, seconds: float = 2.0, w: int = 640, h: int = 360, fps: int = 10) -> bytes:
    """A VP9 WebM whose brightness rises by 10 each frame (so a frame's time can be read back)."""
    import av

    with av.open(str(path), "w") as out:
        st = out.add_stream("libvpx-vp9", rate=fps)
        st.width, st.height, st.pix_fmt = w, h, "yuv420p"
        for i in range(int(seconds * fps)):
            arr = np.full((h, w, 3), min(250, 10 * i), dtype=np.uint8)
            for p in st.encode(av.VideoFrame.from_ndarray(arr, format="rgb24")):
                out.mux(p)
        for p in st.encode():
            out.mux(p)
    return path.read_bytes()


def _page(pageid: int = 501, *, title: str = "File:Ocean waves at dawn.webm", lic: str = "cc-by-4.0",
          short: str = "CC BY 4.0", restrictions: str = "", duration: float = 20.0, w: int = 1920, h: int = 1080,
          size: int = 20_000_000, cats: str = "Ocean surface waves|Sunrise", desc: str = "Waves rolling in") -> dict:
    url = "https://upload.wikimedia.org/wikipedia/commons/a/ab/" + title.removeprefix("File:").replace(" ", "_")
    return {
        "pageid": pageid, "title": title, "index": 1,
        "videoinfo": [{
            "width": w, "height": h, "duration": duration, "size": size, "mediatype": "VIDEO", "url": url,
            "descriptionurl": f"https://commons.wikimedia.org/wiki/{title.replace(' ', '_')}",
            "thumburl": "https://upload.wikimedia.org/thumb/x.jpg",
            "derivatives": [
                {"src": url + "/480p.vp9.webm", "type": 'video/webm; codecs="vp9"', "width": 854, "height": 480},
                {"src": url + "/1080p.vp9.webm", "type": 'video/webm; codecs="vp9"', "width": 1920, "height": 1080},
            ],
            "extmetadata": {k: {"value": v} for k, v in {
                "License": lic, "LicenseShortName": short, "LicenseUrl": "https://creativecommons.org/licenses/by/4.0",
                "Restrictions": restrictions, "Artist": '<a href="//commons.wikimedia.org/wiki/User:Kai">Kai &amp; Co</a>',
                "Categories": cats, "ImageDescription": desc,
            }.items()},
        }],
    }


class TestCommonsRules(unittest.TestCase):
    def test_licences_accepted_and_refused(self) -> None:
        lic = lambda **m: ms._wm_licence({"License": "", "LicenseShortName": "", **m})  # noqa: E731
        self.assertEqual(lic(License="cc0"), ("Creative Commons", "CC0"))
        self.assertEqual(lic(License="cc-by-4.0"), ("Creative Commons", "CC BY"))
        self.assertEqual(lic(License="cc-by-3.0"), ("Creative Commons", "CC BY"))
        self.assertEqual(lic(License="pd", LicenseShortName="Public domain"), ("Public Domain", ""))
        for refused in ("cc-by-sa-4.0", "cc-by-nc-4.0", "cc-by-nd-4.0", "gfdl", ""):
            self.assertIsNone(lic(License=refused), refused)
        self.assertIsNone(lic(License="cc0", Restrictions="personality"))  # people shown need their consent
        self.assertIsNone(lic(License="cc0", NonFree="true"))

    def test_candidate_filters_content_length_and_picks_file(self) -> None:
        good = ms._wm_candidate(_page(), {})
        self.assertIsNotNone(good)
        self.assertEqual((good["license"], good["needs_credit"], good["creator"]), ("CC BY", True, "Kai & Co"))
        self.assertEqual(good["title"], "Ocean waves at dawn")
        self.assertIn("Sunrise", good["tags"])
        for bad in (_page(title="File:Police clash at protest.webm"), _page(cats="War in Ukraine"),
                    _page(desc="Keynote speech at a conference"), _page(duration=1.5), _page(duration=900),
                    _page(w=480, h=270), _page(lic="cc-by-sa-4.0"),
                    _page(title="File:Neuron visualization with labels.webm"), _page(desc="Gameplay screen recording")):
            self.assertIsNone(ms._wm_candidate(bad, {}))
        # Small originals are downloaded as they are; 4K or huge files use the 1080p transcode.
        self.assertTrue(ms._wm_pick_file(_page()["videoinfo"][0])[0].endswith(".webm"))
        self.assertNotIn("1080p", ms._wm_pick_file(_page()["videoinfo"][0])[0])
        self.assertTrue(ms._wm_pick_file(_page(w=3840, h=2160)["videoinfo"][0])[0].endswith("/1080p.vp9.webm"))
        self.assertTrue(ms._wm_pick_file(_page(size=500_000_000)["videoinfo"][0])[0].endswith("/1080p.vp9.webm"))
        self.assertEqual([p["key"] for p in ms.providers("video")][0], "wikimedia")
        self.assertNotIn("wikimedia", [p["key"] for p in ms.providers("image")])

    def test_busy_search_is_retried_then_explained(self) -> None:
        busy = mock.Mock(status_code=200, json=lambda: {"error": {"code": "search-error", "info": "Search is currently too busy."}})
        ok = mock.Mock(status_code=200, json=lambda: {"query": {"pages": [_page()]}})
        with mock.patch.object(ms, "_get", side_effect=[busy, ok]) as get, mock.patch.object(ms.time, "sleep"):
            results, _more = ms._wm_search(("ocean",), "any", 1, {})
        self.assertEqual((get.call_count, len(results)), (2, 1))
        with mock.patch.object(ms, "_get", return_value=busy), mock.patch.object(ms.time, "sleep"):
            with self.assertRaises(StudioError):
                ms._wm_search(("ocean",), "any", 1, {})


class TestClipConversionAndPlayback(Base):
    def test_webm_is_converted_to_silent_h264_mp4(self) -> None:
        import av

        src = self.tmp / "in.webm"
        _webm(src, seconds=3.0, w=640, h=360)
        out = self.tmp / "out.mp4"
        info = transcode_to_mp4(src, out, max_side=320, max_seconds=2.0)
        self.assertEqual((info["width"], info["height"]), (320, 180))
        with av.open(str(out)) as c:
            self.assertEqual([s.type for s in c.streams], ["video"])
            self.assertEqual(c.streams.video[0].codec_context.name, "h264")
        self.assertAlmostEqual(info["seconds"], 2.0, delta=0.15)
        (self.tmp / "junk.webm").write_bytes(b"not a video")
        with self.assertRaises(StudioError):
            transcode_to_mp4(self.tmp / "junk.webm", self.tmp / "junk.mp4")
        self.assertFalse((self.tmp / "junk.mp4").exists())

    def test_wikimedia_download_rechecks_licence_and_saves_credit(self) -> None:
        raw = _webm(self.tmp / "src.webm", seconds=2.0)
        with mock.patch.object(ms, "_wm_query", return_value={"query": {"pages": [_page()]}}), \
                mock.patch.object(ms, "_download", return_value=raw) as dl:
            ok, msg, aid = ms.download_media(self.cfg, "wikimedia", "video", "501", "nature")
            self.assertTrue(ok, msg)
            again = ms.download_media(self.cfg, "wikimedia", "video", "501", "nature")
        self.assertEqual(dl.call_count, 1)  # the second time it's already in the library
        self.assertEqual(again[2], aid)
        asset = get_media(self.db_path, aid)
        self.assertEqual((asset["kind"], asset["provider"], asset["license_status"]), ("video", "wikimedia", "Creative Commons"))
        self.assertTrue(asset["file_path"].endswith(".mp4"))
        self.assertIn("Kai & Co", asset["attribution_text"])
        self.assertIn("CC BY 4.0", asset["attribution_text"])
        # The licence changed on Commons since the search: nothing is downloaded.
        with mock.patch.object(ms, "_wm_query", return_value={"query": {"pages": [_page(502, lic="cc-by-sa-4.0")]}}), \
                mock.patch.object(ms, "_download") as dl2:
            with self.assertRaises(StudioError):
                ms.download_media(self.cfg, "wikimedia", "video", "502", "nature")
            dl2.assert_not_called()

    def test_clip_starts_past_its_opening_without_running_out(self) -> None:
        self.assertEqual(rm.clip_offset(20.0, 12.0), 3.0)  # 15% in
        self.assertEqual(rm.clip_offset(10.0, 9.0), 0.9)  # never so late that it would loop
        self.assertEqual(rm.clip_offset(8.0, 12.0), 0.0)  # too short: start at the beginning (it loops)
        self.assertEqual(rm.clip_offset(20.0, 12.0, start=4.0), 4.0)
        path = self.tmp / "ramp.webm"
        _webm(path, seconds=4.0, w=160, h=90, fps=10)  # brightness 10 per frame = 100 per second
        src = rm.ClipSource(path, 160, 90, 10, span=20)  # 2 s needed of a 4 s clip: starts at 0.6 s
        first = float(np.asarray(src.frame(0)).mean())
        src.close()
        self.assertAlmostEqual(first, 60, delta=12)
        plain = rm.ClipSource(path, 160, 90, 10)
        self.assertLess(float(np.asarray(plain.frame(0)).mean()), 12)
        plain.close()


class TestClipsStyle(Base):
    def _clip(self, title: str, tags: list[str], seconds: float = 2.0) -> int:
        from tests.test_media_library_visuals import _mp4

        self.seed += 1
        ok, msg, aid = add_media_asset(
            self.cfg, f"{title}.mp4", _mp4(self.tmp / f"c{self.seed}.mp4", seconds=seconds, w=320 + self.seed * 2, h=180),
            title=title, category="technology", license_status="Original Creation", provider="manual_upload",
            external_id=f"clip{self.seed}", tags=tags,
        )
        self.assertTrue(ok, msg)
        return int(aid)

    def test_clips_mode_makes_three_or_four_long_scenes(self) -> None:
        srt = self.tmp / "v.srt"
        cues, t = [], 0.0
        for i in range(15):  # 45 s of 3 s subtitle lines
            cues.append(f"{i + 1}\n00:00:{int(t):02d},000 --> 00:00:{int(t + 3):02d},000\nLine number {i + 1} of the story\n")
            t += 3
        srt.write_text("\n".join(cues), encoding="utf-8")
        lo, hi = av_svc.scene_lengths_for_mode("clips")
        scenes = av_svc.split_srt_into_scenes({"voiceover_subtitle_path": str(srt)}, min_sec=lo, max_sec=hi)
        self.assertIn(len(scenes), (3, 4))
        self.assertTrue(all(s["duration_sec"] >= 9 for s in scenes))
        self.assertAlmostEqual(scenes[-1]["end_sec"], 45.0)
        normal = av_svc.split_srt_into_scenes({"voiceover_subtitle_path": str(srt)})
        self.assertGreater(len(normal), 5)

    def test_clips_first_then_marked_picture_fallback(self) -> None:
        clip_id = self._clip("Robot arm assembling", ["robot", "arm", "factory"])
        pic_id = self.pic("Robot in a lab", ["robot", "lab"])
        lib = None
        robot = self.scene(1, ["robot arm", "factory robot"])
        robot["duration_sec"] = 12.0
        with mock.patch.object(sel, "find_wikimedia_clip", return_value=None) as wm:
            got = av_svc.acquire_scene_visual(self.cfg, self.idea, robot, visual_mode="clips", aspect_ratio="9:16", library=lib)
            self.assertEqual((got["asset_type"], got["library_asset_id"], got["clip_fallback"]), ("video", clip_id, False))
            wm.assert_not_called()  # the library clip came first
            # The only clip is used now; the next robot scene gets the picture, marked as a fallback.
            second = av_svc.acquire_scene_visual(self.cfg, self.idea, self.scene(2, ["robot lab"]), visual_mode="clips",
                                                 aspect_ratio="9:16", exclude_library_ids={clip_id})
            self.assertEqual((second["asset_type"], second["library_asset_id"], second["clip_fallback"]), ("image", pic_id, True))
            self.assertEqual(wm.call_count, 1)

    def test_commons_clip_used_and_cached_picture_upgraded(self) -> None:
        # Scene 1 first got a picture (an earlier pictures-only run); in clips mode Commons finds a clip.
        self.pic("Ocean at dawn", ["ocean", "waves"])
        sc = self.scene(1, ["ocean waves"])
        first = av_svc.acquire_scene_visual(self.cfg, self.idea, sc, visual_mode="stock", aspect_ratio="9:16")
        self.assertEqual(first["asset_type"], "image")
        wm_clip = self._clip("Ocean surface waves", ["ocean", "surface", "waves"])
        with mock.patch.object(sel, "find_wikimedia_clip", return_value=wm_clip):
            again = av_svc.acquire_scene_visual(self.cfg, self.idea, first, visual_mode="clips", aspect_ratio="9:16",
                                                exclude_library_ids={wm_clip})
        self.assertEqual((again["asset_type"], again["library_asset_id"]), ("video", wm_clip))
        files = sorted(p.suffix for p in av_svc.get_project_assets_cache_dir(self.cfg, self.idea_id).glob("scene_01.*"))
        self.assertEqual(files, [".mp4"])
        # No clip anywhere: the cached picture stays and no new picture is made for it.
        with mock.patch.object(sel, "find_wikimedia_clip", return_value=None), \
                mock.patch.object(av_svc, "generate_ai_image") as ai:
            sc2 = av_svc.acquire_scene_visual(self.cfg, self.idea, self.scene(2, ["ocean waves"]), visual_mode="stock", aspect_ratio="9:16")
            kept = av_svc.acquire_scene_visual(self.cfg, self.idea, sc2, visual_mode="clips", aspect_ratio="9:16",
                                               exclude_library_ids={wm_clip})
            ai.assert_not_called()
        self.assertEqual((kept["asset_type"], kept["cached"], kept["clip_fallback"]), ("image", True, True))

    def test_commons_search_needs_a_keyword_match(self) -> None:
        terms = sel.scene_terms(self.scene(1, ["ocean waves", "beach sunrise"]))
        match = ms._wm_candidate(_page(w=1080, h=1920), {})
        self.assertGreater(sel.score_clip_candidate(match, terms, aspect="9:16", need_sec=12), 3)
        other = ms._wm_candidate(_page(title="File:Tram in Ljubljana.webm", cats="Trams", desc="A tram"), {})
        self.assertEqual(sel.score_clip_candidate(other, terms, aspect="9:16", need_sec=12), 0.0)
        # A keyword only in the long description isn't enough: it must be in the title or categories.
        loose = ms._wm_candidate(_page(title="File:Shipyard aerial view.webm", cats="Shipyards", desc="Ships near the ocean"), {})
        self.assertEqual(sel.score_clip_candidate(loose, terms, aspect="9:16", need_sec=12), 0.0)
        self.assertEqual(sel.clip_search_queries(self.scene(1, ["busy city traffic", "ocean"])), ["busy city traffic", "busy city", "ocean"])
        found = {"results": [{**match, "id": "501"}]}
        with mock.patch("services.media_sources_service.search_media", return_value=found), \
                mock.patch("services.media_sources_service.download_media", return_value=(True, "ok", 77)) as dl:
            metrics: dict = {}
            got = sel.find_wikimedia_clip(self.cfg, self.scene(1, ["ocean waves"]), aspect="9:16", category="nature",
                                          exclude_ids=set(), metrics=metrics)
        self.assertEqual(got, 77)
        dl.assert_called_once_with(self.cfg, "wikimedia", "video", "501", "nature")
        with mock.patch("services.media_sources_service.search_media", side_effect=StudioError("busy")):
            metrics = {}
            self.assertIsNone(sel.find_wikimedia_clip(self.cfg, self.scene(1, ["ocean"]), aspect="9:16", category="nature",
                                                      exclude_ids=set(), metrics=metrics))
            self.assertTrue(metrics["wikimedia_blocked"])


if __name__ == "__main__":
    unittest.main()


class TestOpenversePictureSize(Base):
    def test_picture_smaller_than_listed_stays_in_library_but_not_in_scene(self) -> None:
        small = self.pic("Tiny train", ["train"], w=800, h=600)
        big = self.pic("Big train", ["train"], w=2000, h=1500)
        cands = [{"id": "s1", "title": "Train", "tags": ["train"], "width": 1024, "height": 768, "in_library_id": None}]
        downloads = iter([(True, "ok", small), (True, "ok", big)])
        with mock.patch("services.media_sources_service.search_media", return_value={"results": cands}), \
                mock.patch("services.media_sources_service.download_media", side_effect=lambda *a, **k: next(downloads)):
            exclude: set[int] = set()
            got = sel.find_openverse_picture(self.cfg, self.scene(1, ["train station", "train"]), aspect="9:16",
                                             category="cities", exclude_ids=exclude, metrics={})
        self.assertEqual(got, big)
        self.assertIn(small, exclude)
        self.assertIsNotNone(get_media(self.db_path, small))  # kept in the library
