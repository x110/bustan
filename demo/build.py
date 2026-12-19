"""Finish the demo: trim, cut waits, burn captions, add the end card, export demo/bustan-demo.mp4 (H.264).
Reads raw/recording.webm and raw/timeline.json written by record.py. Uses the ffmpeg bundled with imageio-ffmpeg."""
import json, subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg

HERE = Path(__file__).parent
RAW, TMP = HERE / "raw", HERE / "raw" / "build"
TMP.mkdir(parents=True, exist_ok=True)
FF = imageio_ffmpeg.get_ffmpeg_exe()
W, H, FPS = 1280, 720, 25
VIDEO_LAG = 0.4          # the recording starts about 0.4 s after record.py's clock (measured from frame changes)
END_CARD = 4.0
FADE = 0.25

tl = json.loads((RAW / "timeline.json").read_text())


def font(size, weight="Semibold"):
    f = ImageFont.truetype("/System/Library/Fonts/SFNS.ttf", size)
    try: f.set_variation_by_name(weight)
    except Exception: pass
    return f


def wrap(draw, text, f, max_w):
    lines, line = [], ""
    for word in text.split():
        test = (line + " " + word).strip()
        if draw.textlength(test, font=f) <= max_w: line = test
        else: lines.append(line); line = word
    return lines + [line]


def caption_png(text, path):
    """Lower-third caption over the map (right of the sidebar, clear of the map legend)."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    f = font(29); max_w = 560; pad_x, pad_y, gap = 26, 16, 8
    lines = wrap(d, text, f, max_w)
    while max_w > 200 and len(wrap(d, text, f, max_w - 10)) == len(lines):   # balance the lines: narrowest width, same line count
        max_w -= 10
    lines = wrap(d, text, f, max_w)
    lh = f.getbbox("Ag")[3] - f.getbbox("Ag")[1]
    tw = max(d.textlength(l, font=f) for l in lines)
    bw, bh = tw + 2 * pad_x, len(lines) * lh + (len(lines) - 1) * gap + 2 * pad_y
    cx, bottom = 950, 676
    x0, y0 = cx - bw / 2, bottom - bh
    d.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=14, fill=(16, 28, 21, 222))
    for i, l in enumerate(lines):
        d.text((cx - d.textlength(l, font=f) / 2, y0 + pad_y + i * (lh + gap) - f.getbbox("Ag")[1]), l, font=f, fill=(255, 255, 255, 255))
    im.save(path)


def end_card(path):
    im = Image.new("RGB", (W, H), (28, 58, 39)); d = ImageDraw.Draw(im)
    big, small = font(120, "Bold"), font(34, "Regular")
    t1, t2 = "Bustan", "Water for every block of date palms, from satellite photos."
    d.text(((W - d.textlength(t1, font=big)) / 2, 250), t1, font=big, fill=(255, 255, 255))
    d.text(((W - d.textlength(t2, font=small)) / 2, 420), t2, font=small, fill=(214, 226, 212))
    im.save(path)


# --- 1. Keep segments of the raw video: from keep_from to end, minus the waits listed in cuts.
start, end = tl["keep_from"], tl["end"]
cuts = sorted(c for c in tl["cuts"] if c[1] > start)
segs, a = [], start
for c0, c1 in cuts:
    if c0 > a: segs.append((a, c0))
    a = max(a, c1)
segs.append((a, end))

def out_time(t):
    """Map a record.py time to a time in the edited video."""
    acc = 0.0
    for s0, s1 in segs:
        if t <= s1: return acc + max(0.0, t - s0)
        acc += s1 - s0
    return acc

main_len = sum(s1 - s0 for s0, s1 in segs)
total = main_len + END_CARD

# --- 2. Captions and end card images.
end_card(TMP / "end.png")
caps = []
for i, (text, c0, c1) in enumerate(tl["captions"]):
    p = TMP / f"cap{i}.png"; caption_png(text, p)
    caps.append((p, out_time(c0), out_time(c1), text))

# --- 3. ffmpeg graph: trim/concat the recording, add the end card, overlay captions with short fades.
inputs = ["-i", str(RAW / "recording.webm")]
fc = []
for i, (s0, s1) in enumerate(segs):
    fc.append(f"[0:v]trim=start={s0 - VIDEO_LAG:.3f}:end={s1 - VIDEO_LAG:.3f},setpts=PTS-STARTPTS,fps={FPS},format=yuv420p[s{i}]")
inputs += ["-loop", "1", "-framerate", str(FPS), "-t", str(END_CARD), "-i", str(TMP / "end.png")]
fc.append(f"[1:v]format=yuv420p,fade=in:st=0:d=0.5[endc]")
fc.append("".join(f"[s{i}]" for i in range(len(segs))) + f"[endc]concat=n={len(segs) + 1}:v=1:a=0[base]")
last = "base"
for k, (p, c0, c1, _) in enumerate(caps):
    dur = c1 - c0
    inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(p)]
    n = k + 2
    fc.append(f"[{n}:v]format=rgba,fade=in:st=0:d={FADE}:alpha=1,fade=out:st={dur - FADE:.3f}:d={FADE}:alpha=1,setpts=PTS+{c0:.3f}/TB[c{k}]")
    fc.append(f"[{last}][c{k}]overlay=0:0:eof_action=pass:enable='between(t,{c0:.3f},{c1:.3f})'[v{k}]")
    last = f"v{k}"

out = HERE / "bustan-demo.mp4"
cmd = [FF, "-v", "error", "-y", *inputs, "-filter_complex", ";".join(fc), "-map", f"[{last}]",
       "-c:v", "libx264", "-preset", "slow", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
       "-movflags", "+faststart", "-t", f"{total:.3f}", str(out)]
subprocess.run(cmd, check=True)

print(f"segments kept: {[(round(a, 2), round(b, 2)) for a, b in segs]}")
print(f"cut out: {round(end - start - main_len, 2)} s of waiting")
for p, c0, c1, t in caps: print(f"  {c0:6.2f}-{c1:6.2f}  {t}")
print(f"{out.name}: {total:.1f} s, {out.stat().st_size / 1e6:.1f} MB")
