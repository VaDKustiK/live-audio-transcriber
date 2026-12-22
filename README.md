# Live Audio Transcriber

Live Audio Transcriber turns meeting audio into live captions shown in a small
floating overlay. It listens to your computer's audio and, optionally, your
microphone. It supports 25 languages, with English selected by default. Speech is
processed on your computer; internet is only needed for the first setup and model
download.

## What it uses

The app uses NVIDIA Parakeet TDT 0.6B v3 for speech recognition, Silero VAD to detect
speech, sherpa-onnx and ONNX Runtime to run the models, and PySide6 (Qt) for the
interface. Audio and language support use sounddevice, pyaudiowpatch on Windows,
PulseAudio/PipeWire tools on Linux, soxr, NumPy, and lingua-language-detector.
The setup scripts use uv to prepare the Python environment.

## Install and run

### From a release

Prebuilt archives for Windows and Linux are on the
[Releases](https://github.com/VaDKustiK/live-audio-transcriber/releases/latest) page.
Python and uv are not needed for these.

#### Windows 10/11

Download `LiveAudioTranscriber-<version>-windows-x64.zip`, extract it and run
`LiveTranscriber.exe`. Windows shows a SmartScreen warning for apps without a code
signature: click "More info", then "Run anyway".

#### Debian 13 with GNOME

Install the system libraries first, then extract and run the release:

```bash
sudo apt update
sudo apt install curl pulseaudio-utils libportaudio2 libxcb-cursor0 libxcb-icccm4 \
  libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-xkb1 \
  libxkbcommon-x11-0 libegl1 libgl1 libfontconfig1 libdbus-1-3 \
  libx11-xcb1 libwayland-client0 libwayland-cursor0 libglib2.0-bin
tar -xzf LiveAudioTranscriber-<version>-linux-x86_64.tar.gz
cd LiveTranscriber
bash gnome-extension/install_gnome_extension.sh
./LiveTranscriber
```

The GNOME helper is required for the overlay to stay on top and be positioned
correctly on Wayland. After installing it, log out and back in, then launch the app.
On X11, the helper is optional.

In both releases the speech models (about 490 MB) are downloaded on first start.
Once downloaded, transcription runs locally.

### From source

#### Windows 10/11

Open PowerShell in the project folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
run.bat
```

Setup installs uv if needed, prepares the environment, and downloads the speech
models (about 490 MB).

#### Debian 13 with GNOME

Install the system libraries, then set up and launch the app:

```bash
sudo apt update
sudo apt install curl pulseaudio-utils libportaudio2 libxcb-cursor0 libxcb-icccm4 \
  libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-xkb1 \
  libxkbcommon-x11-0 libegl1 libgl1 libfontconfig1 libdbus-1-3 \
  libx11-xcb1 libwayland-client0 libwayland-cursor0 libglib2.0-bin
bash scripts/setup.sh
bash gnome-extension/install_gnome_extension.sh
```

The GNOME helper is required for the overlay to stay on top and be positioned
correctly on Wayland. After installing it, log out and back in, then launch the app.
On X11, the helper is optional. Start it with:

```bash
./run.sh
```

The first setup needs an internet connection to download the models. Once downloaded,
transcription runs locally. Right-click the overlay to open Settings.
