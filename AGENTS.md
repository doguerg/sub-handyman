# Agent notes — sub-handyman

Read this before editing. It states what is real in this repo; the README sells the
tool, this file tells you where the edges are.

## The one-file rule

`sub_handyman.py` is the whole product: one file, standard library only, no install
step, no dependency manifest on purpose. Users copy a single file onto a media
machine that has no package index. Adding `requests`, a `requirements.txt`, or a
package directory is a product decision, not a refactor — ask first.

Requires Python 3.10+ and `ffmpeg`/`ffprobe` on `PATH`.

## Commands

| Purpose | Command |
| :--- | :--- |
| Tests | `python3 -m unittest discover -s tests -q` |
| One test | `python3 -m unittest tests.test_sub_handyman.ShiftTests.test_shift_srt_roundtrip -v` |
| Real run | `python3 sub_handyman.py "/path/to/movie.mkv"` |
| JSON for scripts | `python3 sub_handyman.py movie.mkv --json` |

The suite is stdlib `unittest`, not pytest. Any Python 3.10+ interpreter works; on the
original build machine `/usr/bin/python3.12` was used.

## Things that break silently

1. **Never let ffmpeg read stdin.** Every `ffmpeg`/`ffprobe` call must close or
   redirect stdin, otherwise ffmpeg consumes the user's terminal input and the
   process hangs mid-measurement. `test_ffmpeg_never_inherits_stdin` guards this.
2. **Exit codes are the contract.** `0` = measured or nothing to do, `1` = fix
   needed or applied, `2` = usage or measurement error. `--scan` output is consumed by shell
   scripts (`|| echo "needs attention"`); changing them breaks users' cron jobs.
3. **`--fix` writes a `.srt.bak` before touching anything** (`--backup-dir` moves
   where). Never remove or skip that path, including on `--yes`.
4. **Speed drift and step shifts:** the tool checks common frame-rate ratios and
   applies speed correction on `--fix` when clear; when regions still disagree
   without a clean ratio or piecewise fit, it prints the warning rather than
   guessing by averaging.
5. **Report text is bilingual.** Help text comes from `h(...)` and report/error UI
   strings come from `t(...)` in `STRINGS`, in both English and Turkish (`--lang en|tr`).
   Adding a string means adding both.

## Docs pair

`README.md` (English) and `README.tr.md` (Turkish) describe the same behaviour.
A user-visible change updates both files in the same PR, plus `__version__` when
the behaviour changes.

## Layout

| Path | What lives there |
| :--- | :--- |
| `sub_handyman.py` | parser (`.srt` and timestamped `.vtt`), ffprobe probing, alignment scan, writers, report |
| `tests/test_sub_handyman.py` | stdlib unittest cases (parsing, alignment, shifting, piecewise fit, ffmpeg stdin guard, report labels, CLI) |
| `assets/readme/` | README SVG images |
