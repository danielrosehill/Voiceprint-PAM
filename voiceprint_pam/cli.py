"""voiceprint: enrol your voice and check it at login (PAM, through pam_exec).

    sudo voiceprint setup                      # download the speaker-embedding model (once)
    sudo voiceprint enroll --user $USER        # speak 5 short phrases
    voiceprint test --user $USER               # speak once, see the score against your voiceprint
    voiceprint verify --user $USER             # what PAM runs: exit 0 = match, 1 = no match

Files:
    /etc/voiceprint/config.json                # threshold, record seconds, recorder (optional)
    /etc/voiceprint/users/<user>.json          # the voiceprint (root-owned, 0644)
    /usr/local/share/voiceprint/<model>.onnx   # 3D-Speaker CAM++ (VoxCeleb, English), from sherpa-onnx releases
"""

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

ETC = Path(os.environ.get("VOICEPRINT_ETC", "/etc/voiceprint"))
# Model choice (2026-11-30, test in README): the sherpa-onnx WeSpeaker exports scored other people
# almost as high as the enrolled speaker (impostors 0.68-0.94), while 3D-Speaker CAM++ separated them
# (genuine 0.70-0.71, impostors 0.16-0.39).
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
             "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx")
MODEL_NAME = MODEL_URL.rsplit("/", 1)[-1]
# Named after the model, so a release that changes MODEL_URL downloads the new file on `setup`.
MODEL = Path(os.environ.get("VOICEPRINT_MODEL", f"/usr/local/share/voiceprint/{MODEL_NAME}"))
SR = 16000
DEFAULTS = {
    "threshold": 0.55,       # cosine to the voiceprint needed to pass; `voiceprint test` shows your scores
    "record_seconds": 3.0,   # length of the login sample
    "min_rms_dbfs": -45.0,   # quieter than this counts as silence: fail fast, fall back to the password
    "recorder": "auto",      # auto | pw-record | parecord | arecord
}
PHRASES = [
    "My voice is my second factor today.",
    "The quick brown fox jumps over the lazy dog.",
    "Open the door, it is only me again.",
    "Seven green bottles stand on the kitchen shelf.",
    "I would like to log in to my computer now.",
    "Rain in the morning, sunshine by the afternoon.",
    "Please unlock the screen for the usual user.",
    "Twelve paper boats sail along the quiet river.",
]


def config() -> dict:
    c = dict(DEFAULTS)
    p = ETC / "config.json"
    if p.exists():
        c.update(json.loads(p.read_text()))
    return c


def say(msg: str) -> None:
    # pam_exec `stdout` shows this to the user in a terminal (sudo, su); graphical prompts may not show it
    print(msg, flush=True)


# ---------- audio ----------

def recorder_cmd(name: str, out: str, seconds: float) -> list[str]:
    if name == "auto":
        name = next((r for r in ("pw-record", "parecord", "arecord") if shutil.which(r)), "")
    if name == "pw-record":
        return ["timeout", str(seconds), "pw-record", "--rate", str(SR), "--channels", "1", "--format", "s16", out]
    if name == "parecord":
        return ["timeout", str(seconds), "parecord", "--rate", str(SR), "--channels", "1", "--format", "s16le",
                "--file-format=wav", out]
    if name == "arecord":
        return ["arecord", "-q", "-f", "S16_LE", "-r", str(SR), "-c", "1", "-d", str(max(1, round(seconds))), out]
    raise SystemExit("no recorder found: install pipewire (pw-record), pulseaudio-utils (parecord) or alsa-utils (arecord)")


def read_wav(path: str):
    """16-bit PCM WAV -> mono float32 at 16 kHz. Other formats go through ffmpeg when it is installed."""
    import numpy as np
    try:
        with wave.open(path, "rb") as w:
            ok = w.getsampwidth() == 2 and w.getframerate() == SR
            raw, ch = w.readframes(w.getnframes()), w.getnchannels()
    except (wave.Error, EOFError):
        ok = False
    if not ok:
        if not shutil.which("ffmpeg"):
            raise SystemExit(f"{path}: need 16 kHz 16-bit WAV, or ffmpeg to convert it")
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                             capture_output=True, check=True).stdout
        ch = 1
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x


def as_user_prefix(user: str | None) -> tuple[list[str], int | None]:
    """When running as root (e.g. `sudo voiceprint enroll`), record as the real user: the PipeWire /
    PulseAudio socket lives in that user's /run/user/<uid> and root cannot reach it (2026-11-30:
    "recording failed" on the first real enrolment). Returns the command prefix and the uid."""
    import pwd
    if os.geteuid() != 0 or not user or user == "root":
        return [], None
    pw = pwd.getpwnam(user)
    return ["runuser", "-u", user, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{pw.pw_uid}", f"HOME={pw.pw_dir}"], pw.pw_uid


def record(seconds: float, cfg: dict, user: str | None = None):
    prefix, uid = as_user_prefix(user)
    with tempfile.TemporaryDirectory() as d:
        if uid is not None:
            os.chown(d, uid, -1)  # the recorder runs as the user and must be able to write here
        out = os.path.join(d, "sample.wav")
        subprocess.run(prefix + recorder_cmd(cfg["recorder"], out, seconds), stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=seconds + 10)
        if not os.path.exists(out) or os.path.getsize(out) < 1000:
            raise RuntimeError("recording failed (no microphone, or no access to the audio server)")
        return read_wav(out)


def dbfs(x) -> float:
    import numpy as np
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-9))


# ---------- embeddings ----------

_extractor = None


def embed(x):
    import numpy as np
    import sherpa_onnx
    global _extractor
    if _extractor is None:
        if not MODEL.exists():
            raise SystemExit(f"model missing: run `sudo voiceprint setup` (expected {MODEL})")
        _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODEL), num_threads=2, provider="cpu"))
    s = _extractor.create_stream()
    s.accept_waveform(sample_rate=SR, waveform=x)
    s.input_finished()
    if not _extractor.is_ready(s):
        raise RuntimeError("sample too short to embed")
    e = np.array(_extractor.compute(s), dtype=np.float64)
    return e / np.linalg.norm(e)


def voiceprint_path(user: str) -> Path:
    return ETC / "users" / f"{user}.json"


def load_voiceprint(user: str):
    import numpy as np
    p = voiceprint_path(user)
    if not p.exists():
        raise SystemExit(f"no voiceprint for {user}: run `sudo voiceprint enroll --user {user}`")
    v = json.loads(p.read_text())
    if v.get("model") != MODEL_NAME:
        raise SystemExit(f"voiceprint for {user} was made with {v.get('model')}, not {MODEL_NAME}: "
                         f"re-enrol with `sudo voiceprint enroll --user {user}`")
    c = np.array(v["centroid"], dtype=np.float64)
    return c / np.linalg.norm(c), v


def score(x, user: str) -> float:
    c, _ = load_voiceprint(user)
    return float(embed(x) @ c)


# ---------- commands ----------

def cmd_setup(a):
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    if MODEL.exists() and not a.force:
        print(f"model present: {MODEL}")
    else:
        tmp = MODEL.with_suffix(".part")
        print(f"downloading {MODEL_URL}")
        urllib.request.urlretrieve(MODEL_URL, tmp)
        tmp.replace(MODEL)
        MODEL.chmod(0o644)
        print(f"saved {MODEL} ({MODEL.stat().st_size // 1024} KiB)")
    (ETC / "users").mkdir(parents=True, exist_ok=True)
    if not (ETC / "config.json").exists():
        (ETC / "config.json").write_text(json.dumps(DEFAULTS, indent=1) + "\n")
        print(f"wrote {ETC / 'config.json'}")


def cmd_enroll(a):
    import numpy as np
    cfg = config()
    samples = []
    if a.files:
        for f in a.files:
            x = read_wav(f)
            # long recordings: one embedding per few-second window, so every part of the file counts
            step = int(SR * a.window)
            for i in range(0, max(1, len(x) - step + 1), step):
                w = x[i:i + step]
                if len(w) >= SR and dbfs(w) > cfg["min_rms_dbfs"]:
                    samples.append(embed(w))
        print(f"{len(samples)} windows from {len(a.files)} file(s)")
    else:
        phrases = random.sample(PHRASES, a.samples)
        for i, ph in enumerate(phrases, 1):
            input(f"[{i}/{a.samples}] Press Enter, then read aloud: \"{ph}\" ")
            print(f"  recording {a.seconds:g} s...", flush=True)
            x = record(a.seconds, cfg, a.user)
            if dbfs(x) <= cfg["min_rms_dbfs"]:
                print(f"  too quiet ({dbfs(x):.0f} dBFS), skipped: check the microphone")
                continue
            samples.append(embed(x))
            print(f"  ok ({dbfs(x):.0f} dBFS)")
    if len(samples) < 3:
        raise SystemExit("not enough usable samples (need 3 or more)")
    E = np.array(samples)
    c = E.mean(axis=0)
    c /= np.linalg.norm(c)
    # leave-one-out: how each sample scores against a voiceprint built without it, i.e. what login will see
    loo = [float(E[i] @ ((E.sum(0) - E[i]) / np.linalg.norm(E.sum(0) - E[i]))) for i in range(len(E))]
    rec = {"user": a.user, "centroid": c.tolist(), "samples": len(E), "model": MODEL_NAME,
           "enrolled": time.strftime("%Y-%m-%d"), "self_scores": {"min": round(min(loo), 3), "mean": round(float(np.mean(loo)), 3)}}
    p = voiceprint_path(a.user)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec) + "\n")
    p.chmod(0o644)
    print(f"saved {p}: {len(E)} samples, self-scores min {min(loo):.2f} mean {np.mean(loo):.2f} "
          f"(login threshold {cfg['threshold']})")
    if min(loo) < cfg["threshold"]:
        print("note: some of your own samples score under the threshold; enrol in a quieter spot, "
              "or lower `threshold` in config.json")


def cmd_test(a):
    cfg = config()
    if a.file:
        x = read_wav(a.file)
    else:
        input("Press Enter, then say anything for a few seconds ")
        x = record(cfg["record_seconds"], cfg, a.user)
    print(f"level {dbfs(x):.1f} dBFS, score {score(x, a.user):.3f} (threshold {cfg['threshold']})")


def cmd_verify(a):
    """For PAM. Exit 0 on a match; 1 otherwise (PAM then falls through to the password)."""
    cfg = config()
    try:
        load_voiceprint(a.user)  # fail before recording if the user never enrolled
        if a.file:
            x = read_wav(a.file)
        else:
            say("Voiceprint: speak now...")
            x = record(cfg["record_seconds"], cfg, a.user)
        if dbfs(x) <= cfg["min_rms_dbfs"]:
            say("Voiceprint: heard nothing.")
            sys.exit(1)
        s = score(x, a.user)
    except SystemExit as e:
        say(f"Voiceprint: {e}" if isinstance(e.code, str) else "Voiceprint: unavailable.")
        sys.exit(1)
    except Exception as e:  # noqa: BLE001 - any failure must fall back to the password, never block login
        say(f"Voiceprint: unavailable ({type(e).__name__}).")
        sys.exit(1)
    ok = s >= cfg["threshold"]
    say("Voiceprint: matched." if ok else "Voiceprint: no match.")
    if a.verbose:
        print(f"score {s:.3f} threshold {cfg['threshold']}", file=sys.stderr)
    sys.exit(0 if ok else 1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="voiceprint", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup", help="download the model, create /etc/voiceprint")
    s.add_argument("--force", action="store_true")
    s = sub.add_parser("enroll", help="record (or import) samples and save the voiceprint")
    s.add_argument("--user", default=os.environ.get("SUDO_USER") or os.environ.get("USER"))
    s.add_argument("--samples", type=int, default=5)
    s.add_argument("--seconds", type=float, default=4.0)
    s.add_argument("--files", nargs="+", help="enrol from recordings of you alone instead of the microphone")
    s.add_argument("--window", type=float, default=4.0, help="window length in seconds for --files")
    for name in ("test", "verify"):
        s = sub.add_parser(name)
        s.add_argument("--user", default=os.environ.get("PAM_USER") or os.environ.get("USER"))
        s.add_argument("--file", help="check a recording instead of the microphone")
        if name == "verify":
            s.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    {"setup": cmd_setup, "enroll": cmd_enroll, "test": cmd_test, "verify": cmd_verify}[a.cmd](a)


if __name__ == "__main__":
    main()
