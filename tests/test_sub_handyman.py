"""sub_handyman.py birim testleri (ffmpeg gerektirmez)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sub_handyman as ss  # noqa: E402


SRT_SAMPLE = """1
00:00:01,000 --> 00:00:03,500
Merhaba.

2
00:00:05,250 --> 00:00:07,000
İkinci replik.

3
00:00:09,000 --> 00:00:10,000
Üçüncü.
"""


def write_srt(dirpath: Path, name: str, text: str, bom: bool = False) -> Path:
    p = dirpath / name
    data = text.encode("utf-8")
    if bom:
        data = b"\xef\xbb\xbf" + data
    p.write_bytes(data)
    return p


def make_cues(start: float = 5.0, count: int = 200, seed: int = 7):
    """Düzensiz aralıklı replikler: gerçek altyazıya benzer, periyodik değil."""
    import random
    rnd = random.Random(seed)
    cues, t = [], start
    for _ in range(count):
        dur = rnd.uniform(0.8, 4.5)
        cues.append((t, t + dur))
        t += dur + rnd.uniform(0.15, 6.0) + (12.0 if rnd.random() < 0.05 else 0.0)
    return cues


class ParseTests(unittest.TestCase):
    def test_parse_srt_basic(self):
        with tempfile.TemporaryDirectory() as td:
            p = write_srt(Path(td), "a.srt", SRT_SAMPLE)
            cues = ss.parse_srt(p)
        self.assertEqual(len(cues), 3)
        self.assertAlmostEqual(cues[0][0], 1.0)
        self.assertAlmostEqual(cues[1][1], 7.0)

    def test_parse_srt_bom_and_crlf(self):
        with tempfile.TemporaryDirectory() as td:
            p = write_srt(Path(td), "b.srt", SRT_SAMPLE.replace("\n", "\r\n"), bom=True)
            cues = ss.parse_srt(p)
        self.assertEqual(len(cues), 3)
        self.assertAlmostEqual(cues[2][0], 9.0)

    def test_parse_srt_ignores_garbage(self):
        with tempfile.TemporaryDirectory() as td:
            p = write_srt(Path(td), "c.srt", "reklam\n\n1\n00:00:02,000 --> 00:00:01,000\ngeri\n")
            self.assertEqual(ss.parse_srt(p), [])


class TimestampTests(unittest.TestCase):
    def test_fraction_digit_counts(self):
        # SRT 3 hane, ASS 2 hane, ffmpeg 4 hane yazabilir
        for ts, expected in (("00:00:01,500", 1.5), ("00:00:01,5", 1.5),
                             ("00:00:01,05", 1.05), ("00:00:01,5000", 1.5),
                             ("00:00:01,50", 1.5)):
            with self.subTest(ts=ts):
                self.assertAlmostEqual(ss._ts_to_sec(ss.TS_RE.search(ts)), expected, places=3)


class ReportTests(unittest.TestCase):
    def test_report_uses_plain_labels(self):
        r = ss.measure(make_cues(seed=3), make_cues(seed=3),
                       max(b for _, b in make_cues(seed=3)) + 30)
        r.update({"video": "v.mkv", "subtitle": "v.tr.srt", "lines": 42,
                  "compared_with": "subtitle track inside the video (stream 2)",
                  "needs_fix": False, "aligned": True})
        text = ss.fmt_report(r)
        self.assertIn("offset", text)
        self.assertIn("overlap", text)
        self.assertIn("checks (start/middle/end)", text)
        # kısaltma ve kendi uydurduğum terimler insan çıktısında görünmemeli
        for banned in ("F1", "regions", "match_at_zero", "sibling"):
            self.assertNotIn(banned, text)


class SubprocessTests(unittest.TestCase):
    def test_ffmpeg_never_inherits_stdin(self):
        """ffmpeg stdin'i okur; miras alırsa `yes | ... --fix` onayını yutar."""
        from unittest import mock

        with mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stdout=b"")
            ss._run(["ffprobe", "-version"])
        self.assertIs(run.call_args.kwargs.get("stdin"), ss.subprocess.DEVNULL)

        # ses taraması ilerleme göstergesi için Popen kullanır; aynı kural
        # orada da geçerli: ffmpeg stdin'i miras almamalı.
        import io

        fake = mock.Mock()
        fake.stdout = io.BytesIO(b"")
        fake.stderr = io.BytesIO(b"")
        fake.returncode = 0
        fake.wait.return_value = 0
        with mock.patch("subprocess.Popen", return_value=fake) as popen:
            ss.audio_speech_intervals(Path("x.mkv"), 10.0)
        self.assertIs(popen.call_args.kwargs.get("stdin"), ss.subprocess.DEVNULL)


class SilenceDetectTests(unittest.TestCase):
    def test_leading_sound_does_not_shift_intervals(self):
        # dosya sesle başlıyor: ilk silence_end, silence_start olmadan gelir
        log = ("silence_end: 10.000 | silence_duration: 10.000\n"
               "silence_start: 10.000\n"
               "silence_end: 20.000 | silence_duration: 10.000\n")
        speech = ss.parse_silencedetect(log, duration=30.0)
        self.assertEqual(len(speech), 2)
        self.assertAlmostEqual(speech[0][0], 0.0, places=2)
        self.assertAlmostEqual(speech[0][1], 10.0, places=2)
        self.assertAlmostEqual(speech[1][0], 20.0, places=2)

    def test_leading_silence_is_handled(self):
        log = ("silence_start: 0\n"
               "silence_end: 5.000 | silence_duration: 5.000\n"
               "silence_start: 15.000\n")
        speech = ss.parse_silencedetect(log, duration=20.0)
        self.assertAlmostEqual(speech[0][0], 5.0, places=2)
        self.assertAlmostEqual(speech[0][1], 15.0, places=2)


class ShiftTests(unittest.TestCase):
    def test_fmt_ts_formats_clamps_and_carries_ms(self):
        self.assertEqual(ss._fmt_ts(3.5), "00:00:03,500")
        self.assertEqual(ss._fmt_ts(-4.0), "00:00:00,000")
        self.assertEqual(ss._fmt_ts(59.9999), "00:01:00,000")
        self.assertEqual(ss._fmt_ts(1.9996), "00:00:02,000")
        self.assertEqual(ss._fmt_ts(7199.9 + 0.2), "02:00:00,100")

    def test_shift_srt_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            p = write_srt(td, "x.srt", SRT_SAMPLE)
            before = ss.parse_srt(p)
            ss.shift_srt(p, -0.5, td / "bak")
            after = ss.parse_srt(p)
            self.assertTrue((td / "bak" / "x.srt.bak").exists())
        for (a0, a1), (b0, b1) in zip(before, after):
            self.assertAlmostEqual(a0 - 0.5, b0, places=2)
            self.assertAlmostEqual(a1 - 0.5, b1, places=2)

    def test_shift_srt_clamps_at_zero(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            p = write_srt(td, "z.srt", SRT_SAMPLE)
            before = ss.parse_srt(p)
            ss.shift_srt(p, -30.0, td / "bak")
            after = ss.parse_srt(p)
        # sıfıra yaslanan replik süresini korumalı, 0.2 sn'ye çökmemeli
        self.assertAlmostEqual(after[0][0], 0.0, places=2)
        self.assertAlmostEqual(after[0][1] - after[0][0], before[0][1] - before[0][0], places=2)
        self.assertGreater(after[0][1] - after[0][0], 2.0)

    def test_shift_srt_reads_cp1254_and_unmapped_byte(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            p = td / "w.tr.srt"
            body = b"1\n00:00:02,000 --> 00:00:04,000\nG\xfcne\xfeli bir g\xfcn.\x81\n"
            p.write_bytes(body)
            ss.shift_srt(p, 1.0, td / "bak")
            text = p.read_bytes().decode("cp1254", errors="replace")
        self.assertIn("Güneşli bir gün.", text)
        self.assertIn("00:00:03,000 --> 00:00:05,000", text)

    def test_shift_srt_preserves_bom_and_text(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            p = write_srt(td, "y.srt", SRT_SAMPLE, bom=True)
            ss.shift_srt(p, 0.0, td / "bak")
            raw = p.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertIn("Merhaba.".encode(), raw)

    def test_shift_srt_keeps_delta_alignment_on_corrupt_cue(self):
        bad_srt = (
            "1\n00:00:01,000 --> 00:00:02,000\nFirst.\n\n"
            "2\n00:00:05,000 --> 00:00:04,000\nReversed corrupt cue.\n\n"
            "3\n00:00:08,000 --> 00:00:09,000\nThird.\n"
        )
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            p = write_srt(td, "bad.srt", bad_srt)
            self.assertEqual(len(ss.parse_srt(p)), 2)
            ss.shift_srt(p, 0.0, deltas=[1.0, 5.0])
            shifted = ss.parse_srt(p)
        self.assertAlmostEqual(shifted[0][0], 2.0, places=2)
        self.assertAlmostEqual(shifted[1][0], 13.0, places=2)

    def test_backup_dir_avoids_overwriting_same_name(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            d1, d2, bak = td / "ep1", td / "ep2", td / "bak"
            d1.mkdir(); d2.mkdir()
            p1 = write_srt(d1, "sub.srt", SRT_SAMPLE)
            p2 = write_srt(d2, "sub.srt", SRT_SAMPLE)
            b1 = ss.shift_srt(p1, 1.0, bak)
            b2 = ss.shift_srt(p2, 2.0, bak)
            self.assertNotEqual(b1, b2)
            self.assertTrue(b1.exists() and b2.exists())


class PartTests(unittest.TestCase):
    """Altyazı farklı kesilmiş bir yayına göre hazırlanmışsa kayma basamaklıdır."""

    @staticmethod
    def _stepped(ref, cuts, deltas):
        def d(t):
            return deltas[sum(1 for c in cuts if t >= c)] if cuts else deltas[0]
        return [(a + d(a), b + d(a)) for a, b in ref]

    def test_step_shifts_are_found(self):
        ref = make_cues(count=700, seed=9)
        cuts = [300.0, 700.0, 1100.0]
        cand = self._stepped(ref, cuts, [10.0, 14.0, 18.0, 22.0])
        res = ss.measure(cand, ref, max(b for _, b in ref) + 30)
        self.assertIn("parts", res)
        self.assertGreaterEqual(len(res["parts"]), 3)
        self.assertEqual(sum(p["lines"] for p in res["parts"]), len(cand))
        self.assertGreater(res["overlap"], 0.9)
        # tek kaymayla ne kadar kalındığı raporda karşılaştırma için duruyor
        self.assertLess(res["overlap_one_value"], res["overlap"])

    def test_fit_parts_preserves_weak_edge_line_counts(self):
        # İlk 5 replik ayrı izole (zayıf parça), ardından iki güçlü basamaklı bölge
        ref = make_cues(start=5.0, count=300, seed=17)
        cuts = [ref[5][0] - 1.0, ref[150][0]]
        cand = self._stepped(ref, cuts, [2.0, 8.0, 16.0])
        res = ss.measure(cand, ref, max(b for _, b in ref) + 40)
        self.assertIn("parts", res)
        self.assertEqual(sum(p["lines"] for p in res["parts"]), len(cand))
        self.assertEqual(len(ss._deltas_from_parts(res["parts"])), len(cand))

    def test_constant_shift_gets_no_parts(self):
        ref = make_cues(count=500, seed=4)
        cand = [(a + 6.0, b + 6.0) for a, b in ref]
        res = ss.measure(cand, ref, max(b for _, b in ref) + 30)
        self.assertNotIn("parts", res)

    def test_dense_reference_does_not_invent_parts(self):
        """Referans yoğunsa yanlış kayma bile 'her replik bir yere oturuyor'
        görünür; parçalı çözüm bu yalana kanmamalı."""
        import random
        rnd = random.Random(21)
        ref, t = [], 0.0
        while t < 1200:
            dur = rnd.uniform(0.8, 3.0)
            ref.append((t, t + dur))
            t += dur + rnd.uniform(0.05, 0.3)   # aşırı yoğun diyalog
        cand = [(a + 4.0, b + 4.0) for a, b in ref]
        res = ss.measure(cand, ref, max(b for _, b in ref) + 30)
        self.assertNotIn("parts", res)
        self.assertAlmostEqual(res["offset"], -4.0, delta=0.2)

    def test_shift_srt_applies_per_cue_offsets(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            p = write_srt(td, "p.srt", SRT_SAMPLE)
            before = ss.parse_srt(p)
            ss.shift_srt(p, 0.0, td / "bak", deltas=[1.0, 2.0, 3.0])
            after = ss.parse_srt(p)
        for (a0, a1), (b0, b1), d in zip(before, after, (1.0, 2.0, 3.0)):
            self.assertAlmostEqual(b0 - a0, d, places=2)
            self.assertAlmostEqual(b1 - a1, d, places=2)


class MeasureTests(unittest.TestCase):
    def test_recovers_known_shift(self):
        ref = make_cues()
        for injected in (7.0, 7.45, -3.33, 12.5):
            cand = [(a + injected, b + injected) for a, b in ref]
            res = ss.measure(cand, ref, max(b for _, b in ref) + 30)
            with self.subTest(injected=injected):
                self.assertAlmostEqual(res["offset"], -injected, delta=0.15)
                self.assertGreater(res["overlap"], 0.95)

    def test_identity_scores_high(self):
        ref = make_cues()
        res = ss.measure(ref, ref, max(b for _, b in ref) + 30)
        self.assertAlmostEqual(res["offset"], 0.0, delta=0.1)
        self.assertGreaterEqual(res["overlap"], 0.95)
        self.assertAlmostEqual(res["speed"], 1.0, places=5)
        self.assertIsNotNone(res["checks_apart"])
        self.assertLessEqual(res["checks_apart"], 1.0)

    def test_detects_fps_scale(self):
        ref = make_cues(count=400, seed=11)
        cand = [(a * (25 / 23.976), b * (25 / 23.976)) for a, b in ref]
        res = ss.measure(cand, ref, max(b for _, b in ref) + 30)
        # ölçek 25/23.976'ya yakın bulunmalı (sabit kayma bu sapmayı taşıyamaz)
        self.assertGreater(abs(res["speed"] - 1.0), 0.02)

    def test_constant_shift_is_not_mistaken_for_scale(self):
        ref = make_cues(count=300, seed=5)
        cand = [(a + 3.4, b + 3.4) for a, b in ref]
        res = ss.measure(cand, ref, max(b for _, b in ref) + 30)
        self.assertAlmostEqual(res["speed"], 1.0, places=5)


class DiscoveryTests(unittest.TestCase):
    def test_find_subtitle_prefers_turkish(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            write_srt(td, "Film.en.srt", SRT_SAMPLE)
            tr = write_srt(td, "Film.tr.srt", SRT_SAMPLE)
            video = td / "Film.mkv"
            video.write_bytes(b"")
            self.assertEqual(ss.find_subtitle(video), tr)

    def test_find_subtitle_avoids_prefix_collision(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            write_srt(td, "Episode 10.tr.srt", SRT_SAMPLE)
            ep1 = td / "Episode 1.mkv"
            ep1.write_bytes(b"")
            self.assertIsNone(ss.find_subtitle(ep1))
            s1 = write_srt(td, "Episode 1.tr.srt", SRT_SAMPLE)
            self.assertEqual(ss.find_subtitle(ep1), s1)

    def test_find_reference_subtitle_skips_excluded(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            en = write_srt(td, "Film.en.hi.srt", SRT_SAMPLE)
            tr = write_srt(td, "Film.tr.srt", SRT_SAMPLE)
            video = td / "Film.mkv"
            video.write_bytes(b"")
            self.assertEqual(ss.find_reference_subtitle(video, exclude=tr), en)
            self.assertIsNone(ss.find_reference_subtitle(video, exclude=en))

    def test_find_subtitle_with_brackets_in_name(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            name = "[Subs] Film [1080p]"
            (td / f"{name}.mkv").write_bytes(b"")
            tr = write_srt(td, f"{name}.tr.srt", SRT_SAMPLE)
            self.assertEqual(ss.find_subtitle(td / f"{name}.mkv"), tr)

    def test_find_videos_includes_mp4(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            (td / "a.mkv").write_bytes(b"")
            (td / "b.mp4").write_bytes(b"")
            (td / "c.nfo").write_bytes(b"")
            names = sorted(p.name for p in ss.find_videos(td))
            self.assertEqual(names, ["a.mkv", "b.mp4"])


class AssTests(unittest.TestCase):
    """ASS/SSA yan dosyaları: ffmpeg'e gerek yok, saf metin."""

    ASS_HEADER = ("[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\n"
                  "Format: Name, Fontname, Fontsize\nStyle: Cap,Noto Sans,46\n\n[Events]\n"
                  "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")

    def write_ass(self, dirpath: Path, name: str, dialogues: list[str]) -> Path:
        p = dirpath / name
        p.write_bytes((self.ASS_HEADER + "\n".join(dialogues) + "\n").encode("utf-8"))
        return p

    def test_parse_ass_reads_dialogue_times(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            f = self.write_ass(td, "a.ass", [
                "Dialogue: 0,0:00:01.00,0:00:03.50,Cap,,0,0,0,,Merhaba.",
                "Dialogue: 0,0:00:05.25,0:00:07.00,Cap,,0,0,0,,İkinci.",
            ])
            self.assertEqual(ss.parse_ass(f), [(1.0, 3.5), (5.25, 7.0)])

    def test_parse_ass_ignores_comments_and_short_lines(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            f = self.write_ass(td, "a.ass", [
                "Comment: 0,0:00:01.00,0:00:02.00,Cap,,0,0,0,,yorum",
                "Dialogue: 0,0:00:01.00,0:00:02.00,Cap,,0,0,0",
                "Dialogue: 0,0:00:02.00,0:00:01.00,Cap,,0,0,0,,ters",
            ])
            self.assertEqual(ss.parse_ass(f), [])

    def test_parse_ass_keeps_text_commas(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            f = self.write_ass(td, "a.ass", ["Dialogue: 0,0:00:01.00,0:00:02.00,Cap,,0,0,0,,bir, iki, üç"])
            self.assertEqual(ss.parse_ass(f), [(1.0, 2.0)])

    def test_parse_cues_dispatches_by_suffix(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            a = self.write_ass(td, "a.ass", ["Dialogue: 0,0:00:01.00,0:00:02.00,Cap,,0,0,0,,x"])
            s = write_srt(td, "a.srt", SRT_SAMPLE)
            self.assertEqual(ss.parse_cues(a), [(1.0, 2.0)])
            self.assertEqual(len(ss.parse_cues(s)), 3)

    def test_shift_ass_matches_shift_srt(self):
        """Kaydırma aritmetiği iki format arasında birebir aynı olmalı."""
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            for delta in (-2.5, 0.0, 3.0):
                a = self.write_ass(td, f"a{delta}.ass", [
                    "Dialogue: 0,0:00:00.00,0:00:15.05,Cap,,0,0,0,,bir",
                    "Dialogue: 0,0:00:12.60,0:00:37.42,Cap,,0,0,0,,iki",
                ])
                s = write_srt(td, f"s{delta}.srt",
                              "1\n00:00:00,000 --> 00:00:15,050\nbir\n\n"
                              "2\n00:00:12,600 --> 00:00:37,420\niki\n")
                ss.shift_subtitle(a, delta)
                ss.shift_subtitle(s, delta)
                self.assertEqual(ss.parse_cues(a), ss.parse_cues(s), f"delta={delta}")

    def test_shift_ass_preserves_styles_and_text(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            f = self.write_ass(td, "a.ass", [
                "Dialogue: 0,0:00:01.00,0:00:02.00,Cap,,0,0,0,,{\\an8}bir, iki",
            ])
            before = f.read_text(encoding="utf-8")
            ss.shift_ass(f, 2.0)
            after = f.read_text(encoding="utf-8")
            kind = lambda t: [ln for ln in t.splitlines() if ln.startswith(("Style:", "Format:", "["))]
            self.assertEqual(kind(before), kind(after))
            self.assertIn("{\\an8}bir, iki", after)
            self.assertIn("0:00:03.00,0:00:04.00", after)

    def test_shift_ass_writes_santiseconds_and_backup(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            f = self.write_ass(td, "a.ass", ["Dialogue: 0,0:00:01.00,0:00:02.00,Cap,,0,0,0,,x"])
            bak = ss.shift_ass(f, 1.5)
            self.assertTrue(bak.exists())
            self.assertIn("0:00:02.50,0:00:03.50", f.read_text(encoding="utf-8"))

    def test_find_subtitle_accepts_ass(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            video = td / "Film.mkv"
            video.write_bytes(b"")
            a = self.write_ass(td, "Film.tr.ass", ["Dialogue: 0,0:00:01.00,0:00:02.00,Cap,,0,0,0,,x"])
            self.assertEqual(ss.find_subtitle(video), a)

    def test_find_subtitle_prefers_srt_over_ass_same_language(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            video = td / "Film.mkv"
            video.write_bytes(b"")
            self.write_ass(td, "Film.tr.ass", ["Dialogue: 0,0:00:01.00,0:00:02.00,Cap,,0,0,0,,x"])
            srt = write_srt(td, "Film.tr.srt", SRT_SAMPLE)
            self.assertEqual(ss.find_subtitle(video), srt)


class CLIRegressionTests(unittest.TestCase):
    def test_scan_fix_preserves_exit_code_2_after_error(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            v1 = td / "a.mkv"; v1.write_bytes(b"")
            v2 = td / "b.mkv"; v2.write_bytes(b"")
            sub2 = write_srt(td, "b.tr.srt", SRT_SAMPLE)

            def fake_analyze(v, _sub, _audio):
                if v == v1:
                    raise RuntimeError("boom")
                return {
                    "video": str(v), "subtitle": str(sub2), "lines": 3,
                    "offset": -2.0, "overlap": 0.95, "balance": 0.9,
                    "overlap_unchanged": 0.5, "speed": 1.0, "checks": [-2.0, -2.0, -2.0],
                    "checks_apart": 0.0, "compared_with": "audio", "needs_fix": True, "aligned": False,
                }

            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["sub_handyman", "--scan", str(td), "--fix", "--yes", "--json"]), \
                 mock.patch.object(ss, "analyze", side_effect=fake_analyze), \
                 redirect_stdout(buf):
                rc = ss.main()
            self.assertEqual(rc, 2)
            data = ss.json.loads(buf.getvalue())
            self.assertEqual(len(data), 2)
            self.assertIn("error", data[0])
            self.assertTrue(data[1].get("applied"))

    def test_scan_rejects_sub_flag(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            (td / "a.mkv").write_bytes(b"")
            sub = write_srt(td, "x.srt", SRT_SAMPLE)
            with mock.patch.object(sys, "argv", ["sub_handyman", "--scan", str(td), "--sub", str(sub)]):
                rc = ss.main()
            self.assertEqual(rc, 2)

    def test_json_fix_confirmation_writes_prompt_to_stderr_not_stdout(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            v = td / "a.mkv"; v.write_bytes(b"")
            sub = write_srt(td, "a.tr.srt", SRT_SAMPLE)
            res_ok = {
                "video": str(v), "subtitle": str(sub), "lines": 3,
                "offset": 1.0, "overlap": 0.95, "balance": 0.9,
                "overlap_unchanged": 0.5, "speed": 1.0, "checks": [1.0, 1.0, 1.0],
                "checks_apart": 0.0, "compared_with": "audio", "needs_fix": True, "aligned": False,
            }
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(sys, "argv", ["sub_handyman", str(v), "--fix", "--json"]), \
                 mock.patch.object(ss, "analyze", return_value=res_ok), \
                 mock.patch.object(sys, "stdin", io.StringIO("error\n")), \
                 redirect_stdout(out), redirect_stderr(err):
                rc = ss.main()
            self.assertEqual(rc, 1)
            payload = ss.json.loads(out.getvalue())
            self.assertNotIn("applied", payload)  # "error" must NOT confirm
            self.assertIn("[y/N]", err.getvalue())

    def test_analyze_cleans_up_temp_file_on_failure(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            v = td / "m.mkv"; v.write_bytes(b"")
            cues = make_cues(count=25)
            lines = []
            for idx, (a, b) in enumerate(cues, 1):
                lines.append(f"{idx}\n{ss._fmt_ts(a)} --> {ss._fmt_ts(b)}\nLine {idx}\n")
            write_srt(td, "m.tr.srt", "\n".join(lines))

            created_tmps = []
            orig_mkstemp = __import__("tempfile").mkstemp

            def spy_mkstemp(*args, **kwargs):
                fd, name = orig_mkstemp(*args, **kwargs)
                created_tmps.append(Path(name))
                return fd, name

            with mock.patch("tempfile.mkstemp", side_effect=spy_mkstemp), \
                 mock.patch.object(ss, "probe_streams", return_value=[{"index": 2, "codec_type": "subtitle", "codec_name": "srt"}]), \
                 mock.patch.object(ss, "extract_embedded_srt", side_effect=RuntimeError("extract fail")), \
                 mock.patch.object(ss, "_run", return_value="duration=N/A"):
                with self.assertRaises(RuntimeError) as ctx:
                    ss.analyze(v, None, False)
            self.assertIn("duration=N/A", str(ctx.exception))
            self.assertTrue(created_tmps and not any(p.exists() for p in created_tmps))

    def test_bilingual_error_messages_respect_lang(self):
        ss.LANG = "en"
        self.assertTrue(ss.t("cmd_failed", cmd="ffmpeg").startswith("command failed"))
        self.assertTrue(ss.t("audio_scan_failed", msg="x").startswith("could not scan audio"))
        self.assertIn("could not read video duration", ss.t("duration_missing"))


if __name__ == "__main__":
    unittest.main()
