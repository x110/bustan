"""Add a spoken voice-over to bustan-demo.mp4 -> bustan-demo-voiceover.mp4 (the captioned video is kept as is).

Uses the macOS `say` voice on this computer (nothing leaves the machine). Each line starts when its screen appears
(times come from raw/timeline.json, the log record.py wrote). If a line is too long for its slot, it is spoken faster.
Change the voice:  VOICE="Zoe (Premium)" .venv/bin/python voiceover.py   (download voices in System Settings >
Accessibility > Spoken Content > System voice > Manage Voices)."""
import json, os, re, subprocess
from pathlib import Path
import imageio_ffmpeg

HERE = Path(__file__).parent
TMP = HERE / "raw" / "vo"; TMP.mkdir(parents=True, exist_ok=True)
FF = imageio_ffmpeg.get_ffmpeg_exe()
VOICE, RATE, MAX_RATE = os.environ.get("VOICE", "Samantha"), 175, 215
VIDEO = HERE / "bustan-demo.mp4"
OUT = HERE / "bustan-demo-voiceover.mp4"

tl = json.loads((HERE / "raw" / "timeline.json").read_text())
k0 = tl["keep_from"]                                    # no waits were cut, so video time = record time - keep_from
assert not tl["cuts"], "waits were cut: map times through build.out_time before using this script"
mark = {m[0].split(":")[0]: m[1] - k0 for m in tl["marks"]}
cap = [c[1] - k0 for c in tl["captions"]]                # caption start times, in the order record.py made them
def duration(path):
    err = subprocess.run([FF, "-i", str(path)], capture_output=True, text=True).stderr
    h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err).groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


total = duration(VIDEO)

# (start, latest end, words). Numbers are the real values the app showed in this recording (see NOTES.md).
LINES = [
    (cap[0] + 0.3, cap[1], "Bustan gives date palm farmers plain answers, from satellite photos and weather."),
    (cap[1] + 0.2, cap[2], "Here is the farm in Liwa. Twenty-two hectares, getting thirty millimetres of water a week."),
    (cap[2] + 0.2, cap[3], "Canopy density splits the farm into dense, medium and sparse areas, compared within the farm itself."),
    (cap[3] + 0.2, mark["irrigation 15"] - 0.2, "Water stress gives one clear answer. Tell Bustan how much you irrigate, and it updates."),
    (mark["irrigation 15"] + 0.1, mark["irrigation 50"] - 0.3, "At fifteen millimetres a week, water may be short."),
    (mark["irrigation 50"] + 0.1, mark["irrigation 30"] - 0.3, "At fifty, it may be more than the palms need."),
    (mark["irrigation 30"] + 0.1, cap[5], "Back at thirty, water looks enough."),
    (cap[5] + 0.2, cap[6], "Explain results shows how that answer was worked out."),
    (cap[6] + 0.1, cap[7], "First: are the palms drying? Here, no."),
    (cap[7] + 0.2, cap[8], "Then, how much water the palms need in this weather,"),
    (cap[8] + 0.2, cap[9], "and how much they actually received."),
    (cap[9] + 0.2, tl["end"] - k0, "The result is highlighted: water looks enough."),
    (tl["end"] - k0 + 0.4, total - 0.2, "Bustan. Know how your date palms are doing, in plain words."),
]




clips = []
for i, (start, latest, text) in enumerate(LINES):
    rate, path = RATE, TMP / f"line{i}.aiff"
    while True:
        subprocess.run(["say", "-v", VOICE, "-r", str(rate), "-o", str(path), text], check=True)
        d = duration(path)
        if start + d <= latest or rate >= MAX_RATE: break
        rate += 10
    flag = "" if start + d <= latest + 0.05 else f"  <-- runs {start + d - latest:.1f}s past its slot"
    print(f"{start:6.2f}-{start + d:6.2f} (slot ends {latest:6.2f}) rate {rate}: {text}{flag}")
    clips.append((path, start))

inputs, fc = ["-i", str(VIDEO)], []
for i, (p, start) in enumerate(clips):
    inputs += ["-i", str(p)]
    ms = int(start * 1000)
    fc.append(f"[{i + 1}:a]aresample=48000,aformat=channel_layouts=mono,adelay={ms}:all=1[a{i}]")
fc.append("".join(f"[a{i}]" for i in range(len(clips))) + f"amix=inputs={len(clips)}:normalize=0,"
          f"loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,apad,atrim=0:{total:.3f}[vo]")
subprocess.run([FF, "-v", "error", "-y", *inputs, "-filter_complex", ";".join(fc), "-map", "0:v", "-map", "[vo]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart", "-shortest", str(OUT)], check=True)
print(f"{OUT.name}: {duration(OUT):.1f} s, {OUT.stat().st_size / 1e6:.1f} MB, voice {VOICE}")
