#!/usr/bin/env python3
"""Sub-handyman — altyazı senkron denetleyici ve düzeltici.

Bir video dosyası ile yanındaki `.srt` altyazının zamanlamasını ölçer; kayma
varsa yedek alarak düzeltir.

Ölçüm yöntemi: videodaki gömülü altyazı (yoksa yandaki referans altyazı ya da ses)
referans alınır, aday altyazının her repliği konuşma maskesine oturtulur. Kayma
-25..+25 sn aralığında taranır, en iyi örtüşme veren değer seçilir. Bilinen FPS
oranları denenir ve baş/orta/son bölge tutarlılığı ölçülür; sabit kayma yetmezse
parçalı kayma (step shifts) hesaplanır.

Kullanım:
  sub_handyman.py "<film.mkv>"                # sadece ölç, rapor et
  sub_handyman.py "<film.mkv>" --fix          # kaymayı düzelt (yedek alır)
  sub_handyman.py "<film.mkv>" --fix --yes    # soru sormadan düzelt
  sub_handyman.py "<film.mkv>" --sub alt.srt  # belirli altyazıyı ölç
  sub_handyman.py "<film.mkv>" --audio        # sesi referans al
  sub_handyman.py --scan <klasör>             # klasördeki tüm videoları tara
  sub_handyman.py "<film.mkv>" --backup-dir D # .bak dosyalarını D dizinine koy
  sub_handyman.py "<film.mkv>" --lang tr      # rapor dili (en | tr)
  sub_handyman.py "<film.mkv>" --json         # makine okunur JSON çıktı
  sub_handyman.py --version                   # sürümü yazdır

Çıkış kodları: 0 ölçüm/gerek yok, 1 düzeltme yapıldı (veya yapılması gerekiyor
ama --fix yok), 2 kullanım ya da ölçüm hatası.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

__version__ = "1.3.4"

# ---------------------------------------------------------------- i18n
# CLI metinleri iki dilli. Varsayılan İngilizce; SUB_HANDYMAN_LANG=tr ya da
# --lang tr ile Türkçe. JSON alan adları dile bağlı değil.
LANG = os.environ.get("SUB_HANDYMAN_LANG", "en")

STRINGS = {
    "no_srt": {"en": "no subtitle (.srt/.ass) next to the video",
               "tr": "yanında altyazı (.srt/.ass) yok"},
    "too_short": {"en": "subtitle too short ({n} cues)", "tr": "altyazı çok kısa ({n} replik)"},
    "ref_too_short": {"en": "the file it is compared with is too short",
                      "tr": "karşılaştırma dosyası çok kısa"},
    "emb_method": {"en": "subtitle track inside the video (stream {i})",
                   "tr": "videonun içindeki altyazı izi (stream {i})"},
    "sib_method": {"en": "subtitle file next to the video ({name})",
                   "tr": "video yanındaki altyazı dosyası ({name})"},
    "audio_method": {"en": "sound (when speech starts and stops)",
                     "tr": "ses (konuşmanın başlayıp bittiği anlar)"},
    "warn_scale": {"en": "the subtitle was probably timed for a different frame rate "
                         "({scale:.5f}x): one fixed shift cannot fix this, --fix applies a "
                         "speed correction as well",
                   "tr": "altyazı büyük ihtimalle farklı bir kare hızına göre hazırlanmış "
                         "({scale:.5f} kat): tek kaydırma yetmez, --fix hız düzeltmesi de uygular"},
    "warn_region": {"en": "the checks at the start, middle and end disagree by {spread:.1f}s: "
                          "one fixed shift will not fix this",
                    "tr": "baş, orta ve sondaki ölçümler {spread:.1f} sn ayrışıyor: "
                          "tek kaydırma bunu düzeltmez"},
    "sub_line": {"en": "    subtitle: {name} ({cues} lines)",
                 "tr": "    altyazı: {name} ({cues} replik)"},
    "shift_line": {"en": "    offset: {shift:+.2f}s · overlap: {match:.1f}% "
                         "(unchanged: {zero:.1f}%)",
                   "tr": "    kayma: {shift:+.2f} sn · örtüşme: {match:.1f}% "
                         "(değiştirmeden: {zero:.1f}%)"},
    "steps_line": {"en": "    offset: not one value, the subtitle fits the video in {n} parts, "
                         "{lo:+.2f}s to {hi:+.2f}s",
                   "tr": "    kayma: tek değer değil, altyazı videoya {n} parçada oturuyor "
                         "({lo:+.2f} ile {hi:+.2f} sn)"},
    "steps_overlap_line": {"en": "    overlap: {match:.1f}% (unchanged: {zero:.1f}%)",
                           "tr": "    örtüşme: {match:.1f}% (değiştirmeden: {zero:.1f}%)"},
    "steps_parts_line": {"en": "    parts start at: {parts}",
                         "tr": "    parçaların başladığı yerler: {parts}"},
    "scale_line": {"en": "    speed correction: {scale:.5f}x", "tr": "    hız düzeltmesi: {scale:.5f} kat"},
    "ref_line": {"en": "    compared with: {method}", "tr": "    karşılaştırma: {method}"},
    "regions_line": {"en": "    checks (start/middle/end): {regions}",
                     "tr": "    kontroller (baş/orta/son): {regions}"},
    "low_conf": {"en": "    not sure: the two files do not line up well, look before changing anything",
                 "tr": "    emin değil: iki dosya iyi örtüşmüyor, değiştirmeden önce kontrol et"},
    "scan_progress": {"en": "    scanning the sound: {pct:3d}%",
                      "tr": "    ses taranıyor: {pct:3d}%"},
    "measure_error": {"en": "measurement failed: {err}", "tr": "ölçüm hatası: {err}"},
    "cmd_failed": {"en": "command failed: {cmd}", "tr": "komut başarısız: {cmd}"},
    "audio_scan_failed": {"en": "could not scan audio: {msg}", "tr": "ses taranamadı: {msg}"},
    "unknown_error": {"en": "unknown error", "tr": "bilinmeyen hata"},
    "duration_missing": {"en": "could not read video duration (duration=N/A)",
                         "tr": "video süresi okunamadı (duration=N/A)"},
    "scan_sub_conflict": {"en": "--sub cannot be combined with multi-video --scan",
                          "tr": "--sub çoklu video tarayan --scan ile birlikte kullanılamaz"},
    "no_videos": {"en": "no video files found", "tr": "klasörde video bulunamadı"},
    "need_target": {"en": "give a video file, or --scan DIR",
                    "tr": "bir video dosyası ya da --scan DİZİN ver"},
    "confirm": {"en": "    → shift by {shift:+.2f}s? [y/N] ",
                "tr": "    → {shift:+.2f} sn kaydırılsın mı? [e/H] "},
    "confirm_steps": {"en": "    → move the {n} parts separately? [y/N] ",
                      "tr": "    → {n} parça ayrı ayrı kaydırılsın mı? [e/H] "},
    "applied": {"en": "    done, backup: {path}", "tr": "    yapıldı, yedek: {path}"},
    "yes": {"en": ("y", "yes"), "tr": ("e", "evet")},
}


def t(key: str, **kw) -> str:
    entry = STRINGS[key]
    return entry.get(LANG, entry["en"]).format(**kw)


THRESH_OK = 0.90          # bu örtüşmenin üstü: hizalı say
THRESH_LOW = 0.55         # bunun altı: güvenilir ölçüm değil
MIN_DELTA = 0.35          # bu kadar kayma "kayma var" sayılır (saniye)
COARSE_STEP = 0.10
FPS_SCALES = (25 / 23.976, 24 / 23.976, 23.976 / 25, 23.976 / 24, 25 / 24, 24 / 25)
FINE_STEP = 0.02
COARSE_RANGE = 25.0
REGION_COUNT = 3
# parçalı kayma: altyazı bazen videonun tamamına tek kaymayla oturmaz, çünkü
# altyazı reklam araları farklı kesilmiş bir yayına göre hazırlanmıştır. O zaman
# kayma zamanla basamak basamak değişir; her parça kendi kaymasını alır.
PIECE_WINDOW = 180.0      # kayma ölçülen pencere (saniye)
PIECE_STRIDE = 60.0       # pencerelerin kaydırılma adımı
PIECE_MIN_CUES = 12       # pencerede ölçüm için gereken en az replik
PIECE_PENALTY = 0.8       # yeni parça açmanın bedeli (replik başına 1.0 üzerinden)
PIECE_GAIN = 0.01         # parçalı çözüm ancak bu kadar kazanırsa kullanılır


# ---------------------------------------------------------------- srt okuma
TS_RE = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)")


def _ts_to_sec(m: re.Match | None) -> float:
    if m is None:
        return 0.0
    # kesir basamak sayısı sabit değil: SRT 3 hane, ASS 2 hane, ffmpeg 4 hane yazabilir
    frac = float("0." + m.group(4))
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + frac


def parse_srt(path: Path) -> list[tuple[float, float]]:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace").replace("\r", "")
    cues = []
    for line in text.split("\n"):
        if "-->" not in line:
            continue
        parts = line.split("-->")
        m1, m2 = TS_RE.search(parts[0]), TS_RE.search(parts[1])
        if not m1 or not m2:
            continue
        a, b = _ts_to_sec(m1), _ts_to_sec(m2)
        if b > a:
            cues.append((a, b))
    return cues


# ---------------------------------------------------------------- ass okuma
# ASS/SSA yan dosyaları: `Dialogue: 0,0:00:00.00,0:00:15.05,Style,...` biçimi.
# Zaman damgası iki haneli kesir kullanır (santisecond), metin alanı virgül
# içerebildiği için split(maxsplit=9) şart. `Comment:` satırları atlanır.
ASS_DIALOGUE_RE = re.compile(r"^\s*Dialogue:\s*(.*)$")


def parse_ass(path: Path) -> list[tuple[float, float]]:
    text = path.read_bytes().decode("utf-8-sig", errors="replace").replace("\r", "")
    cues = []
    for line in text.split("\n"):
        m = ASS_DIALOGUE_RE.match(line)
        if not m:
            continue
        fields = m.group(1).split(",", 9)
        if len(fields) < 10:
            continue
        m1, m2 = TS_RE.search(fields[1]), TS_RE.search(fields[2])
        if not m1 or not m2:
            continue
        a, b = _ts_to_sec(m1), _ts_to_sec(m2)
        if b > a:
            cues.append((a, b))
    return cues


SUB_EXTS = {".srt", ".ass", ".ssa"}


def parse_cues(path: Path) -> list[tuple[float, float]]:
    """Uzantıya bakıp doğru okuyucuyu seçer: .srt/.vtt -> parse_srt, .ass/.ssa -> parse_ass."""
    if path.suffix.lower() in (".ass", ".ssa"):
        return parse_ass(path)
    return parse_srt(path)


# ------------------------------------------------------------- ffmpeg/ffprobe
def _run(cmd: list[str]) -> str:
    # stdin=DEVNULL şart: ffmpeg stdin'i okur ve `--fix` onayına boruyla gelen
    # cevabı (yes | sub_handyman --fix) yutup onayı sessizce iptal ettirir
    p = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or b"").decode("utf-8", "replace")[:400].strip()
                           or t("cmd_failed", cmd=" ".join(cmd[:3])))
    return p.stdout.decode("utf-8", "replace")


def probe_streams(video: Path) -> list[dict]:
    out = _run(["ffprobe", "-v", "error", "-show_entries",
                "stream=index,codec_type,codec_name:stream_tags=language,title",
                "-of", "json", str(video)])
    return json.loads(out).get("streams", [])


def extract_embedded_srt(video: Path, stream_index: int, dest: Path) -> Path:
    _run(["ffmpeg", "-v", "error", "-y", "-i", str(video),
          "-map", f"0:{stream_index}", "-c:s", "srt", str(dest)])
    return dest


def parse_silencedetect(log: str, duration: float = 0.0) -> list[tuple[float, float]]:
    """silencedetect log'undan konuşma aralıkları (sessizliğin tümleyeni).

    ffmpeg dosya sesle başlıyorsa ilk `silence_end`i `silence_start` olmadan
    yazar. O durumda 0..end aralığı konuşmadır ve çiftler bir kaymamalıdır.
    """
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log)]
    if not duration:
        m = re.search(r"Duration: (\d+):(\d+):(\d+\.?\d*)", log)
        duration = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 0.0

    speech: list[tuple[float, float]] = []
    cursor = 0.0
    if ends and (not starts or ends[0] <= starts[0]):
        lead = ends.pop(0)
        if lead > 0:
            speech.append((0.0, lead))
        cursor = lead
    if len(ends) < len(starts):
        ends = ends + [duration] * (len(starts) - len(ends))

    for a, b in zip(starts, ends):
        a = max(cursor, max(0.0, a))
        b = max(b, cursor)
        if duration:
            b = min(b, duration)
        if a > cursor:
            speech.append((cursor, a))
        cursor = max(cursor, b)
    if duration and cursor < duration:
        speech.append((cursor, duration))
    return speech


def audio_speech_intervals(video: Path, duration: float,
                           noise_db: int = -32, min_silence: float = 0.3) -> list[tuple[float, float]]:
    """Sesi ffmpeg silencedetect ile tarayıp konuşma aralıklarını çıkarır.

    numpy bağımlılığı yok: sessizlik aralıklarının tümleyeni konuşmadır.

    Tarama uzun filmde dakikalar sürer (2 saatlik dosyada ~70 saniye). Bu yüzden
    ffmpeg'in `-progress` çıktısı okunur ve terminale bağlıysa tek satırlık yüzde
    gösterilir. Boru, cron ve testlerde `stderr` bir tty olmadığı için hiçbir şey
    basılmaz: çıktı kirlenmez.
    """
    import threading

    show = sys.stderr.isatty()
    cmd = ["ffmpeg", "-v", "info", "-nostats", "-progress", "pipe:1",
           "-i", str(video), "-map", "0:a:0",
           "-af", f"silencedetect=noise={noise_db}dB:d={min_silence}",
           "-f", "null", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL)

    def _progress() -> None:
        if not show or duration <= 0:
            return
        for raw in proc.stdout:                      # type: ignore[union-attr]
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("out_time_us="):
                continue
            try:
                done = int(line.split("=", 1)[1]) / 1_000_000
            except ValueError:
                continue
            pct = min(100, max(0, int(done / duration * 100)))
            sys.stderr.write("\r" + t("scan_progress", pct=pct) + "   ")
            sys.stderr.flush()

    watcher = threading.Thread(target=_progress, daemon=True)
    watcher.start()
    err = b"".join(proc.stderr) if proc.stderr is not None else b""
    proc.wait()
    watcher.join(timeout=5)
    if show:
        sys.stderr.write("\r" + " " * 40 + "\r")
        sys.stderr.flush()

    log = err.decode("utf-8", "replace")
    if proc.returncode != 0:
        last_line = (log.strip().splitlines() or [t("unknown_error")])[-1][:200]
        raise RuntimeError(t("audio_scan_failed", msg=last_line))
    return parse_silencedetect(log, duration)


# ------------------------------------------------------------------ ölçüm
def _mask_from_cues(cues, duration: float, step: float) -> bytearray:
    n = max(1, int(duration / step) + 2)
    m = bytearray(n)
    for a, b in cues:
        lo, hi = max(0, int(a / step)), min(n, int(b / step) + 1)
        if hi > lo:
            m[lo:hi] = b"\x01" * (hi - lo)
    return m


def _dilate(mask: bytearray, k: int) -> bytearray:
    if k <= 0:
        return mask
    n = len(mask)
    d = bytearray(mask)
    for i in range(n):
        if mask[i]:
            lo, hi = max(0, i - k), min(n, i + k + 1)
            d[lo:hi] = b"\x01" * (hi - lo)
    return d


def _prefix(mask: bytearray) -> list[int]:
    from itertools import accumulate
    return list(accumulate(mask, initial=0))


def _f1(cues, cum: list[int], step: float, shift: float,
        ref_cum: list[int] | None = None,
        deltas: list[float] | None = None) -> tuple[float, float]:
    """(F1, kesinlik) döndürür. Arama F1 ile, karar kesinlikle verilir.

    Sadece kesinlik kullanmak yanıltıcı: maskenin yoğun olduğu bir bölgeye
    kaydırmak kesinliği yükseltir ama hiçbir replik doğru yere oturmaz. F1 iki
    hatayı birden cezalandırır.

    `deltas` verilirse her replik kendi kaymasıyla yerleştirilir (parçalı kayma);
    o durumda `shift` kullanılmaz.
    """
    n = len(cum) - 1
    tp = den_c = 0
    lo_span, hi_span = None, None
    pairs = zip(cues, deltas) if deltas is not None else ((c, shift) for c in cues)
    for (a, b), d in pairs:
        lo, hi = int((a + d) / step), int((b + d) / step)
        if lo < 0 or hi >= n:
            continue
        hi = max(hi, lo)
        tp += cum[hi + 1] - cum[lo]
        den_c += hi - lo + 1
        lo_span = lo if lo_span is None else min(lo_span, lo)
        hi_span = hi if hi_span is None else max(hi_span, hi)
    if not den_c or lo_span is None or hi_span is None:
        return 0.0, 0.0
    # duyarlılık paydası genişletilmemiş referanstan: genişletme payı
    # eşleşmeyi abartmasın, aksi halde kusursuz hizalama bile 1.0 vermez
    ref_cum = ref_cum if ref_cum is not None else cum
    den_ref = ref_cum[hi_span + 1] - ref_cum[lo_span]
    if not den_ref:
        return 0.0, 0.0
    # tp'yi yerinde kırpmak precision'ı da kırpardı: sınırlama yalnız duyarlılıkta
    prec = min(1.0, tp / den_c)
    rec = min(1.0, tp / den_ref)
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return f1, prec


def best_shift(cues, cum: list[int], step: float, lo: float, hi: float,
               sub_step: float = 1.0, ref_cum: list[int] | None = None) -> tuple[float, float]:
    best_sc, best_sh = -1.0, 0.0
    k0, k1 = int(round(lo / sub_step)), int(round(hi / sub_step))
    for k in range(k0, k1 + 1):
        sh = k * sub_step
        sc = _f1(cues, cum, step, sh, ref_cum)[0]
        # eşit skorda 0'a yakın kayma tercih edilir: düzenli aralıklı repliklerde
        # birden çok kayma aynı skoru verir, keyfi olanı seçmek yanlış düzeltme üretir
        if sc > best_sc + 1e-12 or (abs(sc - best_sc) <= 1e-12 and abs(sh) < abs(best_sh)):
            best_sc, best_sh = sc, sh
    return best_sc, best_sh


def _scale_cues(cues, scale: float):
    return [(a * scale, b * scale) for a, b in cues] if scale != 1.0 else cues


def _cue_scores(cues, fine: list[int], cands: list[float], step: float) -> list[list[float]]:
    """Her repliğin her aday kaymadaki oturuşu (0..1, çevresiyle birlikte)."""
    return [[_cue_offset_score(c, fine, off, step) for off in cands] for c in cues]


def _best_path(rows: list[list[float]], penalty: float) -> list[int]:
    """Viterbi: her repliğe bir kayma seç, kayma değiştirmenin bedeli var."""
    k = len(rows[0])
    dp = list(rows[0])
    back = [[0] * k for _ in rows]
    for i in range(1, len(rows)):
        new = [0.0] * k
        for j in range(k):
            best, bi = -1e9, j
            for p in range(k):
                v = dp[p] - (penalty if p != j else 0.0)
                if v > best:
                    best, bi = v, p
            new[j] = best + rows[i][j]
            back[i][j] = bi
        dp = new
    j = max(range(k), key=lambda x: dp[x])
    path = [0] * len(rows)
    for i in range(len(rows) - 1, -1, -1):
        path[i] = j
        j = back[i][j]
    return path


def _cue_offset_score(cue, fine: list[int], off: float, step: float,
                      pad: float = 10.0) -> float:
    """Tek repliğin verilen kaymayla referansa ne kadar oturduğu (Jaccard).

    Yalnız repliğin kendi aralığına bakmak yetmiyor: referansın yoğun olduğu
    yerde her kayma 1.0 veriyor (kesinlik yalanı). Repliğin çevresindeki
    ``pad`` saniyeyi de karşılaştırmaya katmak, yanlış kaymayı ayırır.
    """
    n = len(fine) - 1
    a, b = cue[0] + off, cue[1] + off
    lo, hi = int((a - pad) / step), int((b + pad) / step)
    if lo < 0 or hi >= n or hi <= lo:
        return 0.0
    clip_lo, clip_hi = int(a / step), int(b / step)
    clip_hi = max(clip_hi, clip_lo)
    inter = fine[clip_hi + 1] - fine[clip_lo]
    ref_bins = fine[hi + 1] - fine[lo]
    union = ref_bins + (clip_hi - clip_lo + 1) - inter
    return inter / union if union else 0.0


def fit_parts(cues, fine: list[int], cum: list[int], step: float) -> dict | None:
    """Kayma zamanla basamak basamak değişiyorsa parçaları bulur.

    Önce kayan pencerelerde kayma ölçülür (adaylar), sonra her repliğe aday
    kaymalardan biri seçilir. Seçim açgözlü değil: yeni parça açmanın bedeli
    var, böylece birkaç repliğin gürültüsü yeni parça uydurmaz.
    """
    if not cues:
        return None
    total = max(b for _, b in cues)
    cands: list[float] = []
    t = 0.0
    while t < total:
        win = [c for c in cues if t <= c[0] < t + PIECE_WINDOW]
        if len(win) >= PIECE_MIN_CUES:
            off = best_shift(win, cum, step, -COARSE_RANGE, COARSE_RANGE,
                             sub_step=step, ref_cum=fine)[1]
            if all(abs(off - x) > 0.5 for x in cands):
                cands.append(round(off, 2))
        t += PIECE_STRIDE
    if len(cands) < 2:
        return None

    path = _best_path(_cue_scores(cues, fine, cands, step), PIECE_PENALTY)
    parts = []
    for i, j in enumerate(path):
        if not parts or parts[-1]["pick"] != j:
            parts.append({"pick": j, "from": i, "to": i})
        else:
            parts[-1]["to"] = i
    # 3 replikten kısa parça gürültüdür: önceki parçaya katılır
    merged = []
    for p in parts:
        if merged and (p["to"] - p["from"] + 1) < 3:
            merged[-1]["to"] = p["to"]
        else:
            merged.append(p)
    if len(merged) < 2:
        return None

    # her parçanın kayması kendi replikleriyle yeniden ölçülür
    strong = []
    weak = []
    for p in merged:
        sub = cues[p["from"]:p["to"] + 1]
        d = cands[p["pick"]]
        best = best_shift(sub, fine, step, d - 1.5, d + 1.5, FINE_STEP)[1]
        span = sub[-1][0] - sub[0][0]
        item = {"from": p["from"], "to": p["to"], "offset": round(best, 2)}
        # 10 replik / 30 saniyeden küçük parça kendi kaymasını kanıtlayamaz:
        # jenerik ve çok seyrek diyalogda rastgele bir değer çıkar
        (strong if len(sub) >= 10 and span >= 30 else weak).append(item)
    if not strong:
        return None

    # zayıf parçaların replikleri en iyi oturan güçlü parçanın kaymasını alır
    offs = [s["offset"] for s in strong]
    deltas: list[float | None] = [None] * len(cues)
    for s in strong:
        for i in range(s["from"], s["to"] + 1):
            deltas[i] = s["offset"]
    for w in weak:
        for i in range(w["from"], w["to"] + 1):
            if deltas[i] is not None:
                continue
            scores = [_cue_offset_score(cues[i], fine, o, step) for o in offs]
            j = max(range(len(offs)), key=lambda k: (scores[k], -abs(offs[k] - w["offset"])))
            deltas[i] = offs[j]
    final: list[float] = [d if d is not None else offs[0] for d in deltas]

    # tüm replikleri (zayıf parçalar dahil) baştan sona çalıştır; sum(lines) == len(cues)
    out = []
    for idx, offset in enumerate(final):
        if out and abs(out[-1]["offset"] - offset) < 0.05:
            out[-1]["lines"] += 1
        else:
            out.append({"from": round(cues[idx][0], 2), "offset": offset, "lines": 1})
    f1, prec = _f1(cues, cum, step, 0.0, ref_cum=fine, deltas=final)
    return {"parts": out, "deltas": final, "overlap": prec, "balance": f1}


def measure(cues, ref, ref_end: float) -> dict:
    """ref: referans replik listesi ya da ("audio", konuşma_aralıkları)."""
    step = COARSE_STEP
    if isinstance(ref, tuple) and ref and ref[0] == "audio":
        intervals = ref[1]
        ref_end = max([ref_end] + [b for _, b in intervals])
    else:
        intervals = ref
    raw = _mask_from_cues(intervals, ref_end, step)
    cum = _prefix(_dilate(raw, 2))          # ±0.2 sn tolerans
    fine = _prefix(raw)

    def locate(cs, span=COARSE_RANGE):
        _, sh = best_shift(cs, cum, step, -span, span, sub_step=step, ref_cum=fine)
        f_sc, f_sh = best_shift(cs, fine, step, sh - 1.0, sh + 1.0, FINE_STEP)
        best = f_sh if f_sc > 0 else sh
        return best, _f1(cs, cum, step, best, fine)

    shift, (f1, prec) = locate(cues)
    scale = 1.0

    # sabit kayma yetmiyorsa fps uyuşmazlığı olabilir: bilinen oranları dene
    if f1 < 0.90 and prec < 0.90:
        for cand in FPS_SCALES:
            c_sh, (c_f1, c_prec) = locate(_scale_cues(cues, cand))
            if c_f1 > f1 + 0.05:
                f1, prec, shift, scale = c_f1, c_prec, c_sh, cand

    sc_zero = _f1(cues, cum, step, 0.0, fine)[1]

    # bölgesel tutarlılık: sabit kaymada her bölge aynı değeri vermeli
    regions = []
    if cues:
        cs = _scale_cues(cues, scale)
        total = max(b for _, b in cs)
        for i in range(REGION_COUNT):
            lo, hi = total * i / REGION_COUNT, total * (i + 1) / REGION_COUNT
            sub = [c for c in cs if lo <= c[0] < hi]
            if len(sub) < 10:
                regions.append(None)
                continue
            regions.append(round(best_shift(sub, fine, step, shift - 4.0, shift + 4.0, 0.05)[1], 2))
        vals = [r for r in regions if r is not None]
        spread = round(max(vals) - min(vals), 2) if len(vals) >= 2 else None
    else:
        spread = None

    result = {
        "offset": round(shift, 2),
        "overlap": round(prec, 3),
        "balance": round(f1, 3),
        "overlap_unchanged": round(sc_zero, 3),
        "speed": round(scale, 5),   # altyazı zamanlarına uygulanacak çarpan (1.0 = sadece kayma)
        "checks": regions,
        "checks_apart": spread,
    }

    # kayma tek bir değere oturmuyorsa parçalı çözüm denenir; parça ancak kendi
    # replikleriyle kanıtlanırsa ve ölçülebilir kazanç varsa kullanılır
    if scale == 1.0 and prec < 0.995:
        fit = fit_parts(cues, fine, cum, step)
        if fit and fit["overlap"] > prec + PIECE_GAIN:
            result["overlap_one_value"] = result["overlap"]
            result["overlap"] = round(fit["overlap"], 3)
            result["balance"] = round(fit["balance"], 3)
            result["parts"] = fit["parts"]
    return result


# ------------------------------------------------------------------- yazma
def _backup_path(path: Path, backup_dir: Path | None) -> Path:
    if not backup_dir:
        return Path(str(path) + ".bak")
    cand = backup_dir / (path.name + ".bak")
    if cand.exists():
        stem = f"{path.parent.name}__{path.name}" if path.parent.name else path.name
        cand = backup_dir / (stem + ".bak")
        n = 1
        while cand.exists():
            cand = backup_dir / f"{stem}.{n}.bak"
            n += 1
    return cand


def shift_srt(path: Path, delta: float, backup_dir: Path | None = None,
              scale: float = 1.0, deltas: list[float] | None = None) -> Path:
    """`deltas` verilirse her replik kendi kaymasıyla yazılır (parçalı kayma)."""
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
        encoding = "utf-8"
    except UnicodeDecodeError:
        # UTF-8 geçersizse CP1254 (Türkçe Windows) kodlaması dene
        text = raw.decode("cp1254", errors="replace")
        encoding = "cp1254"
        bom = False
    text = text.replace("\r\n", "\n")
    out = []
    cue_no = 0
    for line in text.split("\n"):
        m = re.match(r"^(\s*)(\d+:\d+:\d+[,.]\d+)(\s*-->\s*)(\d+:\d+:\d+[,.]\d+)(.*)$", line)
        if not m:
            out.append(line)
            continue
        orig_a = _ts_to_sec(TS_RE.search(m.group(2)))
        orig_b = _ts_to_sec(TS_RE.search(m.group(4)))
        if orig_b <= orig_a:
            # parse_srt() bozuk replikleri atlar; deltas indeksinin kaymaması için atla
            out.append(line)
            continue
        d = deltas[cue_no] if deltas is not None and cue_no < len(deltas) else delta
        cue_no += 1
        a = orig_a * scale + d
        b = orig_b * scale + d
        length = max(0.2, b - a)
        if a < 0:
            # sıfırın önüne taşan replik: süresi korunur, sıfıra yaslanır
            a, b = 0.0, length
        else:
            b = max(b, a + 0.2)
        out.append(m.group(1) + _fmt_ts(a) + m.group(3) + _fmt_ts(b) + m.group(5))
    new = "\n".join(out).encode(encoding, errors="replace")
    if bom:
        new = b"\xef\xbb\xbf" + new
    bak = _backup_path(path, backup_dir)
    bak.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, bak)
    path.write_bytes(new)
    return bak


def _fmt_ts(t: float) -> str:
    total_ms = int(round(max(0.0, t) * 1000))
    sec_total, ms = divmod(total_ms, 1000)
    h, rem = divmod(sec_total, 3600)
    mi, s = divmod(rem, 60)
    return f"{h:02d}:{mi:02d}:{s:02d},{ms:03d}"


def _fmt_ass_ts(t: float) -> str:
    """ASS zaman damgası: H:MM:SS.cc (santisecond, saat tek hane)."""
    total_cs = int(round(max(0.0, t) * 100))
    sec_total, cs = divmod(total_cs, 100)
    h, rem = divmod(sec_total, 3600)
    mi, s = divmod(rem, 60)
    return f"{h:d}:{mi:02d}:{s:02d}.{cs:02d}"


def shift_ass(path: Path, delta: float, backup_dir: Path | None = None,
              scale: float = 1.0, deltas: list[float] | None = None) -> Path:
    """ASS yan dosyasının yalnız zaman alanlarını kaydırır; stil ve metin korunur.

    `Dialogue` satırında ilk üç alan (Layer, Start, End) yeniden yazılır, kalanı
    olduğu gibi bırakılır: metin içindeki virgüller, `{\\an8}` gibi etiketler ve
    `[V4+ Styles]` bölümü bozulmaz.
    """
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
        encoding = "utf-8"
    except UnicodeDecodeError:
        text = raw.decode("cp1254", errors="replace")
        encoding = "cp1254"
        bom = False
    text = text.replace("\r\n", "\n")
    out = []
    cue_no = 0
    for line in text.split("\n"):
        m = ASS_DIALOGUE_RE.match(line)
        if not m:
            out.append(line)
            continue
        fields = m.group(1).split(",", 9)
        if len(fields) < 10:
            out.append(line)
            continue
        m1, m2 = TS_RE.search(fields[1]), TS_RE.search(fields[2])
        orig_a = _ts_to_sec(m1)
        orig_b = _ts_to_sec(m2)
        if not m1 or not m2 or orig_b <= orig_a:
            out.append(line)
            continue
        d = deltas[cue_no] if deltas is not None and cue_no < len(deltas) else delta
        cue_no += 1
        a = orig_a * scale + d
        b = orig_b * scale + d
        length = max(0.2, b - a)
        if a < 0:
            a, b = 0.0, length
        else:
            b = max(b, a + 0.2)
        fields[1], fields[2] = _fmt_ass_ts(a), _fmt_ass_ts(b)
        out.append("Dialogue: " + ",".join(fields))
    new = "\n".join(out).encode(encoding, errors="replace")
    if bom:
        new = b"\xef\xbb\xbf" + new
    bak = _backup_path(path, backup_dir)
    bak.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, bak)
    path.write_bytes(new)
    return bak


def shift_subtitle(path: Path, delta: float, backup_dir: Path | None = None,
                   scale: float = 1.0, deltas: list[float] | None = None) -> Path:
    """Uzantıya göre shift_srt / shift_ass seçer."""
    if path.suffix.lower() in (".ass", ".ssa"):
        return shift_ass(path, delta, backup_dir, scale, deltas)
    return shift_srt(path, delta, backup_dir, scale, deltas)


# ------------------------------------------------------------ film bulma
def _sibling_srts(video: Path) -> list[Path]:
    """Video kök adıyla başlayan altyazılar (.srt, .ass, .ssa). glob() değil
    iterdir(): dosya adındaki [ ] karakterleri glob'da karakter sınıfı sayılır ve
    dosya bulunamaz. Sıralama .srt'yi öne alır: aynı ada hem .srt hem .ass varsa
    düzenlenebilir düz metin tercih edilir."""
    stem = video.stem
    try:
        items = list(video.parent.iterdir())
    except OSError:
        return []
    out = []
    for p in items:
        if not (p.is_file() and p.suffix.lower() in SUB_EXTS):
            continue
        if p.name.startswith(stem) and len(p.name) > len(stem) and p.name[len(stem)] in "._- ":
            out.append(p)
    return sorted(out, key=lambda p: (p.suffix.lower() != ".srt", p.name))


def find_subtitle(video: Path) -> Path | None:
    cands = _sibling_srts(video)
    pref = [c for c in cands if re.search(r"\.tr\.", c.name, re.I)]
    return (pref or cands or [None])[0]


def find_reference_subtitle(video: Path, exclude: Path | None = None) -> Path | None:
    """Video yanındaki İngilizce altyazıyı referans olarak bul."""
    for c in _sibling_srts(video):
        if exclude and c.resolve() == exclude.resolve():
            continue
        if re.search(r"[._](en|eng)\b", c.name, re.I):
            return c
    return None


VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".ts"}


def find_videos(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    return sorted(p for p in root.rglob("*")
                  if p.is_file() and p.suffix.lower() in VIDEO_EXTS)


# ------------------------------------------------------------------ sürücü
def analyze(video: Path, sub: Path | None, use_audio: bool) -> dict:
    sub = sub or find_subtitle(video)
    if not sub or not sub.exists():
        return {"video": str(video), "error": t("no_srt")}
    cues = parse_cues(sub)
    if len(cues) < 20:
        return {"video": str(video), "subtitle": str(sub), "error": t("too_short", n=len(cues))}

    streams = probe_streams(video)
    subs = [s for s in streams if s.get("codec_type") == "subtitle"
            and s.get("codec_name") in ("subrip", "srt", "ass", "ssa", "mov_text")]
    def _is_english(stream: dict) -> bool:
        lang = (stream.get("tags", {}).get("language") or "").strip().lower()
        return lang in ("en", "eng") or lang.startswith("en-")

    eng = [s for s in subs if _is_english(s)]
    pick = (eng or subs or [None])[0]

    tmp = None
    m = None
    try:
        if pick and not use_audio:
            import tempfile
            fd, tmp_name = tempfile.mkstemp(prefix="sub_handyman_ref_", suffix=".srt")
            os.close(fd)
            tmp = Path(tmp_name)
            try:
                extract_embedded_srt(video, pick["index"], tmp)
                ref_cues = parse_srt(tmp)
                if len(ref_cues) < 20:
                    raise RuntimeError(t("ref_too_short"))
                ref_end = max(b for _, b in ref_cues) + 30
                m = measure(cues, ref_cues, ref_end)
                m["compared_with"] = t("emb_method", i=pick["index"])
            except Exception:
                pick = None
        if m is None and not use_audio:
            ref = find_reference_subtitle(video, exclude=sub)
            if ref:
                try:
                    ref_cues = parse_srt(ref)
                    if len(ref_cues) < 20:
                        raise RuntimeError(t("ref_too_short"))
                    m = measure(cues, ref_cues, max(b for _, b in ref_cues) + 30)
                    m["compared_with"] = t("sib_method", name=ref.name)
                except Exception:
                    m = None
        if m is None:
            dur_raw = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1", str(video)])
            dur_match = re.search(r"duration=([\d.]+)", dur_raw)
            if not dur_match:
                raise RuntimeError(t("duration_missing"))
            dur = float(dur_match.group(1))
            intervals = audio_speech_intervals(video, dur)
            m = measure(cues, ("audio", intervals), dur)
            m["compared_with"] = t("audio_method")

        parts = m.get("parts")
        m.update({
            "video": str(video),
            "subtitle": str(sub),
            "lines": len(cues),
            "needs_fix": (m["overlap"] >= THRESH_LOW
                          and (bool(parts)
                               or abs(m["offset"]) >= MIN_DELTA
                               or abs(m["speed"] - 1.0) > 0.002)),
            "aligned": (not parts and m["overlap"] >= THRESH_OK and abs(m["offset"]) < MIN_DELTA
                        and abs(m["speed"] - 1.0) <= 0.002),
        })
        if abs(m["speed"] - 1.0) > 0.002:
            m["warning"] = t("warn_scale", scale=m["speed"])
        elif m["checks_apart"] is not None and m["checks_apart"] > 1.5 and not parts:
            m["warning"] = t("warn_region", spread=m["checks_apart"])
        return m
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _mmss(sec: float) -> str:
    m, s = divmod(int(round(sec)), 60)
    return f"{m}:{s:02d}"


def _deltas_from_parts(parts) -> list[float]:
    """Parça listesini replik başına kayma listesine açar."""
    deltas: list[float] = []
    for p in parts:
        deltas.extend([float(p["offset"])] * int(p["lines"]))
    return deltas


def fmt_report(r: dict) -> str:
    name = Path(r.get("video", "?")).stem
    if r.get("error"):
        return f"⚠️  {name}: {r['error']}"
    mark = "✅" if r["aligned"] else ("🔧" if r["needs_fix"] else "❔")
    lines = [f"{mark} {name}"]
    lines.append(t("sub_line", name=Path(r["subtitle"]).name, cues=r["lines"]))
    parts = r.get("parts")
    if parts:
        offs = [p["offset"] for p in parts]
        lines.append(t("steps_line", n=len(parts), lo=min(offs), hi=max(offs)))
        lines.append(t("steps_overlap_line", match=r["overlap"] * 100,
                       zero=r["overlap_unchanged"] * 100))
        shown = parts if len(parts) <= 6 else parts[:6]
        txt = " · ".join(f"{_mmss(p['from'])} {p['offset']:+.2f}" for p in shown)
        if len(parts) > len(shown):
            txt += " · …"
        lines.append(t("steps_parts_line", parts=txt))
    else:
        lines.append(t("shift_line", shift=r["offset"], match=r["overlap"] * 100,
                       zero=r["overlap_unchanged"] * 100))
    if abs(r.get("speed", 1.0) - 1.0) > 0.002:
        lines.append(t("scale_line", scale=r["speed"]))
    lines.append(t("ref_line", method=r["compared_with"]))
    if r.get("checks"):
        reg = " / ".join("?" if x is None else f"{x:+.2f}" for x in r["checks"])
        lines.append(t("regions_line", regions=reg))
    if not r["aligned"] and not r["needs_fix"]:
        lines.append(t("low_conf"))
    if r.get("warning"):
        lines.append(f"    ⚠️  {r['warning']}")
    return "\n".join(lines)


HELP = {
    "desc": {"en": "Measure how far a subtitle is off, and optionally fix it.",
             "tr": "Altyazının ne kadar kaydığını ölçer, istersen düzeltir."},
    "video": {"en": "video file, or a folder to search",
              "tr": "video dosyası ya da taranacak klasör"},
    "scan": {"en": "search a folder for videos (mkv, mp4, m4v, avi, mov, webm, ts)",
             "tr": "klasördeki videoları tara (mkv, mp4, m4v, avi, mov, webm, ts)"},
    "sub": {"en": "use this subtitle instead of the one found automatically",
            "tr": "otomatik bulunan yerine bu altyazıyı kullan"},
    "fix": {"en": "apply the measured shift", "tr": "ölçülen kaydırmayı uygula"},
    "yes": {"en": "do not ask for confirmation", "tr": "onay sorma"},
    "audio": {"en": "compare against the sound instead of a text subtitle",
              "tr": "metin yerine sesle karşılaştır"},
    "json": {"en": "print JSON instead of a report", "tr": "rapor yerine JSON yaz"},
    "backup": {"en": "put .bak files here instead of next to the subtitle",
               "tr": ".bak dosyalarını altyazının yanı yerine buraya koy"},
    "lang": {"en": "report language, en or tr (default: SUB_HANDYMAN_LANG, else en)",
             "tr": "rapor dili, en ya da tr (varsayılan: SUB_HANDYMAN_LANG, yoksa en)"},
    "version": {"en": "print the version", "tr": "sürümü yazdır"},
}


def h(key: str) -> str:
    return HELP[key].get(LANG, HELP[key]["en"])


def main() -> int:
    global LANG
    # --lang hem raporu hem yardım metnini belirler, o yüzden argparse'tan önce okunur
    for i, a in enumerate(sys.argv[1:], 1):
        if a == "--lang" and i + 1 < len(sys.argv):
            LANG = sys.argv[i + 1]
        elif a.startswith("--lang="):
            LANG = a.split("=", 1)[1]
    if LANG not in ("en", "tr"):
        LANG = "en"

    ap = argparse.ArgumentParser(prog="sub_handyman", description=h("desc"))
    ap.add_argument("video", nargs="?", help=h("video"))
    ap.add_argument("--scan", metavar="DIR", help=h("scan"))
    ap.add_argument("--sub", metavar="FILE", help=h("sub"))
    ap.add_argument("--fix", action="store_true", help=h("fix"))
    ap.add_argument("--yes", action="store_true", help=h("yes"))
    ap.add_argument("--audio", action="store_true", help=h("audio"))
    ap.add_argument("--json", action="store_true", help=h("json"))
    ap.add_argument("--backup-dir", metavar="DIR", default=None, help=h("backup"))
    ap.add_argument("--lang", choices=("en", "tr"), default=None, help=h("lang"))
    ap.add_argument("--version", action="version", version=f"sub_handyman {__version__}",
                    help=h("version"))
    args = ap.parse_args()

    if args.lang:
        LANG = args.lang

    if not args.video and not args.scan:
        ap.error(t("need_target"))

    root = Path(args.scan or args.video).expanduser()
    targets = find_videos(root)
    if not targets:
        print(t("no_videos"))
        return 2
    if args.sub and (args.scan or len(targets) > 1):
        print(t("scan_sub_conflict"), file=sys.stderr)
        return 2

    sub_path = Path(args.sub).expanduser() if args.sub else None
    bak_dir = Path(args.backup_dir).expanduser() if args.backup_dir else None
    results, worst = [], 0
    for v in targets:
        try:
            r = analyze(v, sub_path, args.audio)
        except Exception as e:
            r = {"video": str(v), "error": t("measure_error", err=e)}
        results.append(r)

        if not args.json:
            print(fmt_report(r))

        if r.get("needs_fix"):
            worst = max(worst, 1)
            if args.fix:
                go = args.yes
                if not go:
                    try:
                        prompt = (t("confirm_steps", n=len(r["parts"])) if r.get("parts")
                                  else t("confirm", shift=r["offset"]))
                        if args.json:
                            sys.stderr.write(prompt)
                            sys.stderr.flush()
                            line = sys.stdin.readline()
                            if not line:
                                raise EOFError
                            ans = line.strip().lower()
                        else:
                            ans = input(prompt).strip().lower()
                        go = ans in STRINGS["yes"].get(LANG, STRINGS["yes"]["en"])
                    except EOFError:
                        go = False
                if go:
                    # parçalı kaymada her repliğin kendi değeri var
                    deltas = _deltas_from_parts(r["parts"]) if r.get("parts") else None
                    bak_path = shift_subtitle(
                        Path(r["subtitle"]),
                        float(r["offset"]),
                        bak_dir,
                        float(r.get("speed", 1.0)),
                        deltas=deltas,
                    )
                    r["applied"] = True
                    r["backup"] = str(bak_path)
                    if not args.json:
                        print(t("applied", path=bak_path))
        elif r.get("error"):
            worst = max(worst, 2)

    if args.json:
        # --scan her zaman dizi döner (tek sonuçta bile), tek dosya modu nesne
        payload = results if (args.scan or len(results) > 1) else (results[0] if results else {})
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return worst


if __name__ == "__main__":
    sys.exit(main())
