## What changed

<!-- One or two sentences. Which behaviour, which function. -->

## Why

<!-- Which wrong measurement, crash, or missing case this fixes. Issue number if any: #7 -->

## How I verified

Tests plus at least one real measurement. "Tests pass" is not enough on its own; say
which test and show the report of one real run.

```console
$ python3 -m unittest discover -s tests -q
$ ./sub_handyman.py some.mkv
```

## Checklist

- [ ] `python3 -m unittest discover -s tests -q` passes (25 tests)
- [ ] `ffmpeg`/`ffprobe` are never given stdin (see `test_ffmpeg_never_inherits_stdin`)
- [ ] Exit codes unchanged: `0` measured/no action, `1` fix needed or applied, `2` usage error
- [ ] Report keeps plain labels and `--json` stays machine-readable
- [ ] `README.md` and `README.tr.md` updated if any user-visible text changed
- [ ] A `.srt.bak` backup is still written before any `--fix`

## Risk

<!-- What could this break on other people's media? Easy to revert? -->
