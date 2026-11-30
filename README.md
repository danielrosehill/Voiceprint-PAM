# Voiceprint-PAM

Use your voice as a login factor on Linux. You speak for about three seconds, and it compares the
recording with the voiceprint you enrolled. If they match, you're in. If not, you get the usual
password prompt. It works wherever PAM is used: `sudo`, `su`, polkit prompts, and lock screens that
call PAM.

Linux has had face login ([Howdy](https://github.com/boltgolt/howdy)) and fingerprint (`fprintd`) for
years, but nothing maintained for voice. Earlier voice PAM projects used older speaker-modelling
techniques (MFCC + DTW, GMMs) and are unmaintained. This one uses a modern speaker-embedding model and
nothing in it needs compiling.

**Status: v1.0, experimental.**
- **Speaker matching:** tested from recordings (see "Model choice").
- **PAM:** tested through `pamtester` on Ubuntu with PipeWire, as root and as the user. It records from
  the microphone, falls back on silence, an unknown speaker or a missing voiceprint, and takes 0.7 s
  without a voiceprint or 4.5-5 s with recording.
- **Not tested yet:** a live login with the enrolled speaker talking.

## How it works

- **Model:** [3D-Speaker](https://github.com/modelscope/3D-Speaker) CAM++, trained on VoxCeleb (English), run on
  the CPU through [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx). A check takes about 1 s and
  135 MB of RAM.
- **Enrolment:** five short phrases, or existing recordings of you alone. Each is embedded, and the
  average is your voiceprint, stored in `/etc/voiceprint/users/<user>.json` (root-owned).
- **Login:** `pam_exec` runs `/usr/local/lib/voiceprint/pam-voiceprint` as the user logging in, so it
  can use their microphone.
  - It records `record_seconds`.
  - It fails at once on silence, a missing microphone or a missing voiceprint.
  - Otherwise it passes when the cosine similarity reaches `threshold` (default 0.55).
- **Fallback:** the PAM line is `auth sufficient`, placed **before** the normal password stack. A
  non-match or any error goes on to the password, so voice can let you in but never locks you out.

## Threat model: decide for your own setup

A voice factor is a convenience, not a security upgrade. Like Howdy, it is **not as strong as a
password, and must never be the only way in.** Before you turn it on, ask what can reach the
microphone of the machine you're protecting:

- **A recording of you** played back near the microphone can pass. A random phrase per login would
  make that harder, but this version doesn't have that yet.
- **An AI voice clone** can pass too. Voice cloning is cheap and getting better. In one test, a cloned
  voice scored 0.72 against the real person's transcription voiceprint, about the same as a genuine
  match. Embeddings measure "sounds like you", not "is you, live, right now".
- **Malware on the machine itself** could play synthesised speech of your voice into the microphone
  path and pass the check without anyone in the room.

How much any of this matters depends on where the machine sits.
- **A desktop in your own home:** reaching it needs someone in the room with a recording or a clone
  of you, or malware already running on the machine. That's a remote and targeted threat. The author
  built this for that case and is comfortable with it.
- **A shared office or a café:** the same reasoning mostly holds unless you're a specific target of
  social engineering.
- **A machine with valuable access, or one others can get to physically:** keep voice off, or use it
  only for low-stakes prompts.

AI fraud is rising in every direction, so these concerns are legitimate. Whether they're credible
depends on the endpoint and its environment. Everyone sets their own tolerable risk. Anti-spoofing
(liveness detection) is the obvious next feature for anyone who needs more.

## Install

Needs [uv](https://docs.astral.sh/uv/) and one recorder: `pw-record` (PipeWire), `parecord` (PulseAudio) or `arecord` (ALSA).
`ffmpeg` is optional; it lets you enrol from non-WAV recordings.

```bash
git clone https://github.com/danielrosehill/Voiceprint-PAM && cd Voiceprint-PAM
./install.sh
```

What `install.sh` does:
- creates a venv in `/opt/voiceprint`, with its own Python in `/opt/voiceprint-python`;
- puts `voiceprint` in `/usr/local/bin` and the PAM helper in `/usr/local/lib/voiceprint/`;
- adds a **test-only** PAM service `/etc/pam.d/voiceprint-test`;
- downloads the model (about 28 MB) to `/usr/local/share/voiceprint/`.

It doesn't change how you log in.

## Enrol and test

```bash
sudo voiceprint enroll --user $USER        # read 5 phrases aloud
voiceprint test --user $USER               # say anything; prints your score and the threshold
sudo apt install pamtester                 # optional: test the real PAM path without touching sudo
pamtester voiceprint-test $USER authenticate
```

- **Enrol from recordings instead:** `sudo voiceprint enroll --user $USER --files a.flac b.wav`.
  Use recordings with only you speaking; each 4-second window counts as one sample.
- **Microphone:** enrol with the one you'll log in with.
- **Your scores:** enrolment prints your own leave-one-out scores, which are what logins will look like.
- **Threshold:** set `threshold` in `/etc/voiceprint/config.json`.
  - Lower it if you're rejected too often.
  - Raise it if `voiceprint test` gives other people high scores.

## Turn it on for sudo

Keep a root shell open while you edit PAM files. Add the line **above** `@include common-auth` (Debian/Ubuntu):

```
# /etc/pam.d/sudo
auth  sufficient  pam_exec.so quiet stdout /usr/local/lib/voiceprint/pam-voiceprint
@include common-auth
```

`sudo` asks for your voice first, then falls back to the password. If your sudoers has `NOPASSWD`,
sudo never runs PAM authentication, so there's nothing for voice to do there.

Lock screens are experimental. Each desktop has its own PAM service (KDE `kde`, GNOME `gdm-password`,
`login` for the TTY), and some don't show `pam_exec` messages. Without the "speak now" prompt, say
your phrase as soon as the prompt appears.

## Upgrading

A release that changes the model downloads the new one when `install.sh` runs. Voiceprints made with
the old model are refused, and login falls back to the password, until you run
`sudo voiceprint enroll` again.

## Uninstall

Remove the PAM line(s) first, then:

```bash
sudo rm -rf /opt/voiceprint /usr/local/bin/voiceprint /usr/local/lib/voiceprint /usr/local/share/voiceprint \
  /opt/voiceprint-python /etc/voiceprint /etc/pam.d/voiceprint-test
```

## Model choice (2026-11-30)

One speaker was enrolled from 60 s of a room recording (15 four-second windows). Four 4-second clips
were then checked against that voiceprint:
- the same speaker, twice;
- a second man in the same room and on the same microphone;
- a woman on a phone call.

| sherpa-onnx model | Same speaker | Same speaker | Other man, same room | Woman, phone |
|---|---|---|---|---|
| `wespeaker_en_voxceleb_resnet34_LM` | 0.92 | 0.86 | **0.94** | **0.78** |
| `wespeaker_en_voxceleb_resnet34` | 0.89 | 0.85 | **0.92** | **0.68** |
| `wespeaker_en_voxceleb_CAM++` | 0.96 | 0.91 | **0.92** | **0.70** |
| `nemo_en_titanet_small` | 0.70 | 0.70 | 0.47 | 0.04 |
| `3dspeaker_speech_eres2net_sv_en_voxceleb_16k` | 0.72 | 0.65 | 0.40 | 0.15 |
| **`3dspeaker_speech_campplus_sv_en_voxceleb_16k`** (default) | 0.71 | 0.70 | 0.39 | 0.16 |

- **WeSpeaker:** in these ONNX exports run through sherpa-onnx, it scored other people as high as the
  enrolled speaker, so it is unusable here. The same WeSpeaker weights in pyannote do separate these
  speakers, so the cause is probably the export or preprocessing; not investigated.
- **Threshold:** 0.55 sits between the genuine (≥ 0.70) and impostor (≤ 0.39) scores.
- **Caveat:** this was one speaker and three test clips. Check your own scores with `voiceprint test`.

## Files

| Path | What |
|---|---|
| `/etc/voiceprint/config.json` | `threshold`, `record_seconds`, `min_rms_dbfs`, `recorder` |
| `/etc/voiceprint/users/<user>.json` | voiceprint (centroid embedding), sample count, enrolment date, self-scores |
| `/usr/local/share/voiceprint/<model>.onnx` | `3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx` from sherpa-onnx's `speaker-recongition-models` release |

## License

MIT
