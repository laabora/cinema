#!/usr/bin/env python3
"""
CINEMA AI STUDIO — manifest-driven film builder (FFmpeg).

Input : a project.json manifest (see project.example.json)
Output: one finished MP4 (H.264 + AAC), Arabic subtitles burned in.

Usage:
    python3 build_film.py project.example.json
    python3 build_film.py project.example.json --check      # validate inputs only
    python3 build_film.py project.example.json --clips-only # render scene clips only

Requires: ffmpeg + ffprobe on PATH, and an Arabic-capable font installed
(Noto Kufi Arabic / Cairo / Amiri). Everything is local: no API keys, no accounts.

What this does NOT do: it animates still images. It does not generate video
footage and it cannot keep a character's face identical across scenes.
"""
import json
import os
import subprocess
import sys

# ---------------------------------------------------------------- grade presets
# Each preset is an ffmpeg filter chain applied to every scene clip.
GRADES = {
    "neutral":     "eq=contrast=1.02:saturation=1.00,vignette=PI/5.2,noise=alls=2:allf=t",
    "hollywood":   "eq=contrast=1.12:brightness=-0.01:saturation=1.04,"
                   "colorbalance=rs=-0.03:bs=0.06:rm=0.03:bh=-0.02,vignette=PI/4.4,noise=alls=4:allf=t",
    "documentary": "eq=contrast=1.02:saturation=1.02,colorbalance=rs=0.01:bs=0.01,"
                   "vignette=PI/5.6,noise=alls=2:allf=t",
    "ad":          "eq=contrast=1.08:brightness=0.03:saturation=1.16,vignette=PI/6.0",
    "youtube":     "eq=contrast=1.05:brightness=0.01:saturation=1.06,vignette=PI/5.6",
    "reels":       "eq=contrast=1.10:saturation=1.18:brightness=0.02,vignette=PI/5.0",
    "history":     "eq=contrast=1.06:saturation=0.72,colorbalance=rs=0.10:gs=0.05:bs=-0.08,"
                   "vignette=PI/4.8,noise=alls=5:allf=t",
    "night":       "eq=contrast=1.10:brightness=-0.02:saturation=1.02,"
                   "colorbalance=rs=-0.02:bs=0.07:rm=0.02:bh=-0.02,vignette=PI/4.2,noise=alls=4:allf=t",
}

# motion name -> (zoom expr template, x expr template, y expr template)
# %d is replaced with the clip frame count.
MOTIONS = {
    "zoom-in":    ("1+{amp}*on/{n}",        "iw/2-(iw/zoom/2)",         "ih/2-(ih/zoom/2)"),
    "zoom-out":   ("{z0}-{amp}*on/{n}",     "iw/2-(iw/zoom/2)",         "ih/2-(ih/zoom/2)"),
    "pan-right":  ("{zp}+{amp2}*on/{n}",    "(iw-iw/zoom)*(on/{n})",    "ih/2-(ih/zoom/2)"),
    "pan-left":   ("{zp}+{amp2}*on/{n}",    "(iw-iw/zoom)*(1-on/{n})",  "ih/2-(ih/zoom/2)"),
    "tilt-up":    ("{zp}+{amp2}*on/{n}",    "iw/2-(iw/zoom/2)",         "(ih-ih/zoom)*(1-on/{n})"),
    "tilt-down":  ("{zp}+{amp2}*on/{n}",    "iw/2-(iw/zoom/2)",         "(ih-ih/zoom)*(on/{n})"),
    "static":     ("1.02",                  "iw/2-(iw/zoom/2)",         "ih/2-(ih/zoom/2)"),
}


def die(msg):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(1)


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, **kw)
    if r.returncode != 0:
        sys.stderr.write((r.stderr or b"").decode("utf-8", "replace")[-3000:])
        die("ffmpeg failed: %s" % " ".join(cmd[:6]))
    return r


def probe_duration(path):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", path]).decode().strip()
    try:
        return float(out)
    except ValueError:
        die("cannot read duration of %s" % path)


def ass_time(t):
    if t < 0:
        t = 0.0
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    cs = int(round((t - int(t)) * 100))
    if cs == 100:
        s += 1
        cs = 0
    return "%d:%02d:%02d.%02d" % (h, m, s, cs)


def split_line(text, max_chars):
    """Break a caption into readable chunks without cutting words."""
    words, chunks, cur = text.split(), [], ""
    for w in words:
        cand = (cur + " " + w).strip()
        if len(cand) <= max_chars or not cur:
            cur = cand
        else:
            chunks.append(cur)
            cur = w
    if cur:
        chunks.append(cur)
    return chunks


def motion_expr(kind, frames, slow=1.0):
    if kind not in MOTIONS:
        die("unknown motion %r (use one of %s)" % (kind, ", ".join(sorted(MOTIONS))))
    z, x, y = MOTIONS[kind]
    amp = 0.10 * (1.0 / slow)
    zp = 1.06
    amp2 = 0.04 * (1.0 / slow)
    vals = {"n": max(2, frames), "amp": "%.4f" % amp, "amp2": "%.4f" % amp2,
            "z0": "%.4f" % (1.12 + (1.0 - slow) * 0.10), "zp": "%.4f" % zp}
    return z.format(**vals), x.format(**vals), y.format(**vals)


def load_manifest(path):
    if not os.path.exists(path):
        die("manifest not found: %s" % path)
    with open(path, encoding="utf-8") as f:
        try:
            m = json.load(f)
        except json.JSONDecodeError as e:
            die("manifest is not valid JSON: %s" % e)
    base = os.path.dirname(os.path.abspath(path))

    def resolve(p):
        if not p:
            return p
        return p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))

    scenes = m.get("scenes") or []
    if not scenes:
        die("manifest has no scenes")
    for i, s in enumerate(scenes, 1):
        s["image"] = resolve(s.get("image"))
        s["voice"] = resolve(s.get("voice")) if s.get("voice") else None
        if not s["image"]:
            die("scene %d has no image" % i)
    if m.get("music"):
        m["music"]["path"] = resolve(m["music"].get("path"))
    return m, base


def check_inputs(m):
    missing = []
    for i, s in enumerate(m["scenes"], 1):
        for key in ("image", "voice"):
            p = s.get(key)
            if p and not os.path.exists(p):
                missing.append("scene %d %s: %s" % (i, key, p))
    if m.get("music") and m["music"].get("path") and not os.path.exists(m["music"]["path"]):
        missing.append("music: %s" % m["music"]["path"])
    if missing:
        die("missing input files:\n  " + "\n  ".join(missing))
    print("inputs OK: %d scenes" % len(m["scenes"]))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = [a for a in sys.argv[1:] if a.startswith("--")]
    if not args:
        die("usage: build_film.py <project.json> [--check] [--clips-only]")
    manifest_path = args[0]
    m, base = load_manifest(manifest_path)

    W, H = m.get("size", [1920, 1080])
    FPS = int(m.get("fps", 30))
    XFADE = float(m.get("xfade", 0.6))
    LEAD = float(m.get("lead", 0.40))
    TAIL = float(m.get("tail", 0.70))
    END_HOLD = float(m.get("end_hold", 2.0))
    FONT = m.get("font", "Noto Kufi Arabic")
    MAXCHARS = int(m.get("caption_chars", 42))
    WORK = os.path.join(base, m.get("work_dir", "work"))
    CLIP_CRF = str(m.get("clip_crf", 18))
    CLIP_PRESET = m.get("clip_preset", "veryfast")
    OUT = os.path.join(base, m.get("out", "out/film.mp4"))
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)

    check_inputs(m)
    if "--check" in flags:
        return

    scenes = m["scenes"]
    n = len(scenes)

    # ---- per-scene duration: from the voice track when present, else explicit
    durations = []
    for i, s in enumerate(scenes, 1):
        if s["voice"]:
            d = probe_duration(s["voice"]) + LEAD + TAIL
        elif s.get("duration"):
            d = float(s["duration"])
        else:
            die("scene %d needs a voice file or a duration" % i)
        durations.append(d)
    durations[-1] += END_HOLD

    # long films: a chained xfade truncates, so use hard cuts with a short fade
    USE_XFADE = n <= 6
    xf = XFADE if USE_XFADE else 0.0
    starts, acc = [], 0.0
    for d in durations:
        starts.append(acc)
        acc += d - xf
    total = acc + xf
    print("scenes: %d   total: %.2fs   %dx%d@%d" % (n, total, W, H, FPS))

    # ---- 1. scene clips (image + camera motion + grade)
    clips = []
    for i, s in enumerate(scenes):
        frames = max(2, int(round(durations[i] * FPS)))
        z, x, y = motion_expr(s.get("motion", "zoom-in"), frames, float(s.get("slow", 1.0)))
        grade = s.get("grade") or GRADES.get(s.get("style") or m.get("style") or "neutral")
        if not grade:
            die("unknown style for scene %d" % (i + 1))
        up_w, up_h = int(W * 1.0667), int(H * 1.0667)
        vf = ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
              "zoompan=z='%s':x='%s':y='%s':d=1:s=%dx%d:fps=%d,%s,format=yuv420p"
              % (up_w, up_h, up_w, up_h, z, x, y, W, H, FPS, grade))
        out = os.path.join(WORK, "c%02d.mp4" % (i + 1))
        cached = False
        if os.path.exists(out) and os.path.getsize(out) > 10000:
            try:
                cached = abs(probe_duration(out) - durations[i]) <= 0.35
            except SystemExit:
                cached = False
        if cached:
            print("clip %02d cached" % (i + 1))
        else:
            part = out + ".part.mp4"
            if os.path.exists(part):
                os.remove(part)
            run(["ffmpeg", "-y", "-loop", "1", "-framerate", str(FPS), "-t", "%.3f" % durations[i],
                 "-i", s["image"], "-vf", vf, "-frames:v", str(frames), "-an",
                 "-c:v", "libx264", "-crf", CLIP_CRF, "-preset", CLIP_PRESET,
                 "-pix_fmt", "yuv420p", part])
            got = probe_duration(part)
            if abs(got - durations[i]) > 0.5:
                die("clip %02d came out %.2fs, expected %.2fs" % (i + 1, got, durations[i]))
            os.replace(part, out)
            print("clip %02d ok  %.2fs  %s" % (i + 1, durations[i], s.get("motion", "zoom-in")))
        clips.append(out)

    if "--clips-only" in flags:
        print("clips only — done")
        return

    # ---- 2. subtitles (ASS, burned in)
    sub_style = ("Style: Sub,%s,58,&H00FFFFFF,&H000000FF,&H00141414,&H64000000,"
                 "-1,0,0,0,100,100,0,0,1,3.2,1.4,2,90,90,52,1" % FONT)
    title_style = ("Style: Title,%s,104,&H00E9D8FF,&H000000FF,&H00101010,&H78000000,"
                   "-1,0,0,0,100,100,0,0,1,0,0,5,60,60,60,1" % FONT)
    events = []
    for i, s in enumerate(scenes):
        text = (s.get("text") or "").strip()
        if not text or s.get("captions") is False:
            continue
        vs = starts[i] + LEAD
        d = durations[i] - LEAD - TAIL
        chunks = split_line(text, MAXCHARS)
        total_chars = sum(len(c) for c in chunks) or 1
        t0 = vs - 0.08
        for c in chunks:
            dc = (d + 0.08) * len(c) / total_chars
            events.append("Dialogue: 0,%s,%s,Sub,,0,0,0,,%s"
                          % (ass_time(t0), ass_time(t0 + dc), c))
            t0 += dc
    if m.get("title"):
        t_start = starts[-1] + LEAD + (durations[-1] - LEAD - TAIL) + 0.5
        t_end = max(t_start + 1.2, total - 0.4)
        events.append("Dialogue: 1,%s,%s,Title,,0,0,0,,{\\fad(700,700)\\b1}%s"
                      % (ass_time(t_start), ass_time(t_end), m["title"]))
    ass_path = os.path.join(WORK, "subs.ass")
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write("""[Script Info]
ScriptType: v4.00+
PlayResX: %d
PlayResY: %d
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
%s
%s

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
%s
""" % (W, H, sub_style, title_style, "\n".join(events)))

    # ---- 3. video join
    inputs = []
    for c in clips:
        inputs += ["-i", c]
    fc = []
    if USE_XFADE:
        prev = "[0:v]"
        for i in range(1, n):
            trans = scenes[i].get("transition", "fade")
            lab = "[vx%d]" % i
            fc.append("%s[%d:v]xfade=transition=%s:duration=%.2f:offset=%.2f%s"
                      % (prev, i, trans, XFADE, starts[i], lab))
            prev = lab
        fc.append("%sass=%s[vout]" % (prev, ass_path))
    else:
        labels = []
        for i in range(n):
            d = durations[i]
            lab = "[ck%d]" % i
            fc.append("[%d:v]setpts=PTS-STARTPTS,fps=%d,"
                      "fade=t=in:st=0:d=0.25,fade=t=out:st=%.2f:d=0.25,format=yuv420p%s"
                      % (i, FPS, max(0.3, d - 0.3), lab))
            labels.append(lab)
        fc.append("%sconcat=n=%d:v=1:a=0,ass=%s[vout]"
                  % ("".join(labels), n, ass_path))

    # ---- 4. audio: voice on the timeline + music bed with ducking + SFX
    voice_idx = []
    for i, s in enumerate(scenes):
        if not s["voice"]:
            continue
        inputs += ["-i", s["voice"]]
        idx = len(inputs) // 2 - 1
        voice_idx.append((i, idx))
    music = m.get("music") or {}
    music_idx = None
    if music.get("path"):
        inputs += ["-i", music["path"]]
        music_idx = len(inputs) // 2 - 1

    voice_labels = []
    for i, idx in voice_idx:
        ms = int(round((starts[i] + LEAD) * 1000))
        fc.append("[%d:a]aresample=48000,adelay=%d:all=1,apad=pad_dur=0.1[v%d]" % (idx, ms, i))
        voice_labels.append("[v%d]" % i)

    voice_mix = None
    if voice_labels:
        fc.append("%samix=inputs=%d:normalize=0:duration=longest,highpass=f=85,"
                  "acompressor=threshold=-18dB:ratio=3:attack=8:release=180,asplit=2[voiceA][voiceB]"
                  % ("".join(voice_labels), len(voice_labels)))
        voice_mix = "[voiceA]"

    sfx_labels = []
    if m.get("sfx", {}).get("whoosh", True) and n > 1:
        for i in range(1, n):
            ms = int(round((starts[i] - 0.45) * 1000))
            if ms < 0:
                continue
            fc.append("anoisesrc=d=1.1:c=pink:r=48000,highpass=f=220,lowpass=f=3000,"
                      "afade=t=in:st=0:d=0.4,afade=t=out:st=0.5:d=0.6,volume=0.20,"
                      "adelay=%d:all=1[w%d]" % (ms, i))
            sfx_labels.append("[w%d]" % i)
    hits = m.get("sfx", {}).get("hits", [0, "last"])
    for k, t in enumerate(hits):
        if t == "last":
            t = starts[-1]
        fc.append("sine=f=55:d=1.1,afade=t=out:st=0.05:d=1.0,volume=0.32,"
                  "adelay=%d:all=1[h%d]" % (int(round(float(t) * 1000)), k))
        sfx_labels.append("[h%d]" % k)

    mix_inputs, mix_count = [], 0
    if music_idx is not None:
        mstart = float(music.get("start", 0))
        mvol = float(music.get("volume", 0.42))
        fade_out = max(0.5, total - 3.2)
        fc.append("[%d:a]aresample=48000,atrim=start=%.3f,asetpts=N/SR/TB,volume=%.2f,"
                  "afade=t=in:st=0:d=2,afade=t=out:st=%.2f:d=3[mus]"
                  % (music_idx, mstart, mvol, fade_out))
        if music.get("duck", True) and voice_mix:
            fc.append("[mus]%ssidechaincompress=threshold=0.06:ratio=6:attack=20:release=420:makeup=1.1[musd]"
                      % voice_mix)
            mix_inputs.append("[musd]")
        else:
            mix_inputs.append("[mus]")
        mix_count += 1
    if voice_labels:
        mix_inputs.append("[voiceB]" if music_idx is not None else "[voiceA]")
        mix_count += 1
    mix_inputs += sfx_labels
    mix_count += len(sfx_labels)

    if mix_count == 0:
        print("no audio in manifest — writing a silent film")
        fc.append("anullsrc=r=48000:cl=stereo[aout]")
    else:
        fc.append("%samix=inputs=%d:normalize=0:duration=longest,"
                  "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]"
                  % ("".join(mix_inputs), mix_count))

    cmd = (["ffmpeg", "-y"] + inputs + ["-filter_complex", ";".join(fc),
           "-map", "[vout]", "-map", "[aout]",
           "-c:v", "libx264", "-crf", str(m.get("crf", 20)), "-preset", "veryfast",
           "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(FPS), "-g", str(FPS * 2),
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
           "-movflags", "+faststart", "-t", "%.2f" % total, OUT])
    run(cmd)
    size = os.path.getsize(OUT)
    print("done: %s  (%.1f MB, %.2fs)" % (OUT, size / 1048576.0, total))
    with open(os.path.join(WORK, "timing.json"), "w") as f:
        json.dump({"total": total, "starts": starts,
                   "durations": durations}, f, indent=1)


if __name__ == "__main__":
    main()
