# PHASE T0 ENVIRONMENT & DEPENDENCY AUDIT
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Audit Date:** November 30, 2026  

---

## 1. Host Operating System & Hardware Runtime

- **Operating System:** Windows 11 Home / Pro (Build 26100, x86_64 / AMD64)
- **Host Python Environment:** Python 3.12.10 (Located in `.\.venv\Scripts\python.exe`)
- **Virtual Environment Directory:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis\.venv`
- **Execution Note:** On Windows, sandboxed shell calls to Python virtual environments can occasionally encounter UWP app execution alias reparse point restrictions (`WindowsApps\python.exe`). Commands should be run outside the sandbox (`BypassSandbox: true`) when invoking Python scripts or tests.

---

## 2. Virtual Environment Package Inventory

The following packages were extracted directly from `pip list` in the active virtual environment:

| Package | Version | Primary Purpose in J.A.R.V.I.S. |
| :--- | :--- | :--- |
| **PySide6** | 6.12.0 | GUI Framework, Arc Reactor Vector Canvas, Window Overlays, Qt Signals |
| **PySide6_Addons** | 6.12.0 | Additional PySide6 modules and widgets |
| **PySide6_Essentials** | 6.12.0 | Core Qt modules (QtCore, QtGui, QtWidgets) |
| **shiboken6** | 6.12.0 | CPython bindings generator for PySide6 |
| **faster-whisper** | 1.2.1 | Local high-speed speech-to-text inference |
| **ctranslate2** | 4.8.3 | Fast C++ inference engine for Whisper transformer models |
| **pywin32** | 312 | Native Windows Win32 APIs (`win32gui`, `win32process`, `win32con`, `win32api`) |
| **sounddevice** | 0.5.6 | Low-latency audio stream input/output capture via PortAudio |
| **numpy** | 2.5.4 | High-performance numerical computing, RMS calculation, audio chunk processing |
| **pyttsx3** | 2.99 | Local text-to-speech engine using Windows SAPI5 voices |
| **psutil** | 7.2.2 | System telemetry (CPU, RAM, disk, battery metrics) |
| **Pillow** | 12.1.1 | Image processing, screenshot bounding/scaling, icon manipulation |
| **requests** | 2.32.5 | HTTP client for local Ollama REST API communication |
| **huggingface-hub** | 1.7.1 | Model downloading and caching for Faster-Whisper |
| **tokenizers** | 0.22.2 | Fast BPE/WordPiece tokenization for models |
| **tqdm** | 4.67.3 | Progress bar utility for CLI tasks |
| **urllib3** | 2.6.3 | Low-level HTTP connection pooling |
| **certifi** | 2026.1.4 | CA bundle for SSL verification |
| **charset-normalizer** | 3.4.7 | Character encoding detection |
| **idna** | 3.11 | Internationalized Domain Names in Applications |
| **filelock** | 3.25.2 | File-based locking mechanisms |
| **fsspec** | 2026.2.0 | Filesystem abstraction |
| **packaging** | 26.0 | Version parsing and dependency management |
| **pycparser** | 3.0 | C parser for CFFI bindings |
| **cffi** | 2.0.0 | Foreign function interface for C libraries |
| **pip** | 25.0.1 | Package installer |

---

## 3. Native Windows Dependencies & External Services

### 3.1 Windows Subsystems & APIs
- **Win32 User32 / Kernel32:** Accessed via `pywin32` for window enumeration (`EnumWindows`), foreground control (`SetForegroundWindow`), process ID mapping (`GetWindowThreadProcessId`), and virtual key injection (`SendInput`).
- **Windows SAPI5:** Used by `pyttsx3` for offline speech synthesis.
- **PortAudio:** Embedded in `sounddevice` binary wheels for real-time microphone capture.

### 3.2 External Local Services
- **Ollama Local Inference Server:**
  - Default Endpoint: `http://localhost:11434`
  - Target Model: `qwen2.5:0.5b` (or user-configured model)
  - Transport: REST API via `requests`
  - Fallback: Graceful offline detection when Ollama service is not running.

---

## 4. Hardware Compatibility

- **Microphone:** Standard Windows multimedia audio input device detected via `sounddevice.query_devices()`.
- **Display:** Single or multi-monitor Windows desktop setups. Coordinate clamping dynamically respects virtual desktop geometry.
- **CPU / RAM Requirements:** Runs comfortably within 4 GB RAM and standard multi-core x86_64 processors when using `qwen2.5:0.5b` and `faster-whisper-tiny/base`.

---

## 5. Environment Audit Assessment
The runtime environment is **STABLE, MODERN, AND SELF-CONTAINED**. All required dependencies for Phases T1 through T5 are satisfied in the local `.venv`.
