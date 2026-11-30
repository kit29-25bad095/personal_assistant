# J.A.R.V.I.S. Multilingual Personal AI Desktop Assistant

> **Just A Rather Very Intelligent System** — Fully functional, modular personal AI desktop assistant built from scratch for **Windows 11 (64-bit)** with **Python 3.12**, **PySide6 Holographic HUD**, **Faster-Whisper** speech recognition, **SQLite** persistent memory, **centralized 10-language registry**, and Windows automation execution safeguards.

---

## 🌟 Key Architecture & Capabilities

1. **Centralized 10-Language Registry & Policies (`jarvis/languages/`)**:
   - Native support for **10 languages**:
     1. **Tamil** (`ta` / `ta-IN`)
     2. **English** (`en` / `en-US`)
     3. **Hindi** (`hi` / `hi-IN`)
     4. **Telugu** (`te` / `te-IN`)
     5. **Malayalam** (`ml` / `ml-IN`)
     6. **Kannada** (`kn` / `kn-IN`)
     7. **German** (`de` / `de-DE`)
     8. **French** (`fr` / `fr-FR`)
     9. **Spanish** (`es` / `es-ES`)
     10. **Japanese** (`ja` / `ja-JP`)
   - Auto-detects spoken language by default.
   - Preserves mixed-language code-switching (**Tamil-English / Tanglish**, **Hindi-English / Hinglish**).
   - Allows explicit user preference override to remember the response language independently of the input language.
   - Low-confidence uncertainty handling prevents accidental language switching on short phrases or technical words.

2. **Multilingual Speech Recognition & Synthesis (`jarvis/voice/`)**:
   - **Faster-Whisper** with configurable model sizes (`tiny`, `base`, `small`, `medium`, `large-v3`) and CPU/GPU device selection.
   - Non-blocking audio processing with voice activity detection (VAD).
   - Dual-mode Text-to-Speech: **Local** (Windows SAPI / `pyttsx3`) and **Cloud** (`edge-tts` with native neural voices for all 10 languages).
   - Speech interruption and silence controls (`stop_speaking`).
   - Self-feedback suppression: JARVIS will not accidentally trigger on its own spoken voice output.

3. **Hybrid Local & Cloud AI Brain (`jarvis/ai/`)**:
   - **Local Rule-Based Engine**: Works 100% offline out-of-the-box with **zero API keys required**.
   - **Local Ollama Neural LLM**: Native integration with local Ollama daemon (`http://localhost:11434`).
   - **Cloud LLM Abstraction**: Configurable support for **Groq** and **OpenAI** with automatic fallback if credentials are absent or network is interrupted.

4. **Multilingual Intent Router & Command Registry (`jarvis/core/`)**:
   - Maps equivalent phrases in Tamil, English, Hindi, German, Japanese, French, and Spanish to canonical internal actions:
     - Open Notepad (`open notepad`, `Notepad open pannu`, `நோட்பேடை திற`, `Öffne Notepad`, `नोटपैड खोलो`)
     - Open Calculator (`open calculator`, `கால்குலேட்டரை திற`, `Öffne Rechner`, `कैलकुलेटर खोलो`)
     - Open Website (`open website google.com`)
     - Tell Time (`what time is it`, `நேரம் என்ன`, `समय क्या है`)
     - Tell Date (`what is today's date`, `இன்றைய தேதி என்ன`)
     - Save Note (`take a note: ...`, `குறிப்பு எடு: ...`)
     - Retrieve Notes (`show notes`, `குறிப்புகளை காட்டு`)
     - Translate text (`translate 'hello' to German`)
     - Change preferred response language
     - Stop speaking (`silence`, `stop speaking`)
     - System Status / Vitals

5. **Windows Automation & Security Gate (`jarvis/automation/`)**:
   - Safe process spawning without arbitrary shell execution.
   - Whitelist validation (`calc`, `notepad`, `explorer`, `code`, `chrome`, `edge`, `cmd`, `powershell`, etc.).
   - Two-step confirmation gate for sensitive actions (shutdown, restart, clearing memory) requiring affirmative confirmation (`yes`, `confirm`, `சரி`, `हाँ`, `はい`) before execution.

6. **Futuristic PySide6 Holographic HUD (`jarvis/ui/`)**:
   - Dark sci-fi command center aesthetic inspired by Tony Stark's Mark VII console.
   - Animated vector-drawn **Arc Reactor** widget (`QPainter`) with rotational speed and color reactive to assistant states (`IDLE`, `LISTENING`, `PROCESSING`, `SPEAKING`, `ERROR`).
   - Dynamic sinusoidal voice activity waveform visualizer.
   - Telemetry HUD displaying CPU %, RAM free, Disk free, and active AI engine.
   - Memory management screen for notes, conversations, and security audits.
   - Settings dialog for language override, TTS engine, speech rate, and microphone device selection.
   - Seamless CLI HUD mode fallback.

7. **Persistent SQLite Memory (`jarvis/memory/`)**:
   - WAL-mode database storing conversations, notes, settings, reminders, and security audit logs.

---

## 📁 Project Structure

```text
personal-jarvis/
├── pyproject.toml             # Project build configuration and package dependencies
├── requirements.txt           # Dependency requirements (PySide6, Faster-Whisper, etc.)
├── .env.example               # Template for environment settings and provider keys
├── .gitignore                 # Excludes local databases, virtual environments, and cache
├── README.md                  # Comprehensive architectural documentation and manual
├── main.py                    # Unified entry point (GUI, CLI HUD, diagnostics, one-shot)
│
├── jarvis/                    # Core assistant package
│   ├── __init__.py            # Package metadata & exports
│   ├── config.py              # Environment configuration & application whitelist
│   ├── core/                  # Assistant coordinator & command routing
│   │   ├── assistant.py       # Master assistant intelligence coordinator
│   │   ├── command_registry.py# Intent specifications & sensitive action tags
│   │   ├── intent_router.py   # Multilingual pattern matching & intent resolution
│   │   └── conversation_manager.py # Session context windowing & translation routing
│   ├── ai/                    # Reasoning provider implementations
│   │   ├── base.py            # BaseLLMProvider & LLMResponse data models
│   │   ├── local_provider.py  # LocalRuleBasedProvider & OllamaProvider
│   │   └── cloud_provider.py  # OpenAICompatibleProvider (OpenAI & Groq)
│   ├── voice/                 # Speech, Audio, and Language detection
│   │   ├── language_detection.py # Multi-signal LanguageDetectionService
│   │   ├── speech_recognition.py # Faster-Whisper STT engine
│   │   ├── speech_synthesis.py   # Local (SAPI/pyttsx3) & Cloud (Edge-TTS) speech synthesis
│   │   ├── wake_word.py          # "Hey Jarvis" wake-word detection & feedback suppressor
│   │   └── audio_input.py        # Background microphone recording worker
│   ├── languages/             # Language metadata & policies
│   │   ├── registry.py        # Centralized 10-language registry
│   │   └── policies.py        # Language switching, code-switching & fallback policies
│   ├── memory/                # SQLite persistent storage
│   │   ├── database.py        # Connection manager, schemas & migrations
│   │   └── repository.py      # CRUD repository for notes, history, settings, audits
│   ├── automation/            # Windows automation & security
│   │   ├── windows_actions.py # Safe application launcher, browser & folder search
│   │   └── permissions.py     # Whitelist verification & two-step confirmation gate
│   ├── ui/                    # Futuristic PySide6 desktop interface
│   │   ├── main_window.py     # Master holographic HUD window
│   │   ├── hud_widget.py      # Vector Arc Reactor & voice waveform widgets
│   │   ├── settings_dialog.py # Language, TTS, audio device & AI configuration panel
│   │   └── memory_panel.py    # Notes, conversation logs & audit viewer
│   └── utils/                 # Utilities
│       ├── logging_config.py  # Privacy-preserving logging & secret redaction
│       └── diagnostics.py     # Telemetry & hardware probing
│
├── models/                    # Model cache information
│   └── README.md
│
└── tests/                     # Automated unit test suite (35 Tests, 100% Passing)
    ├── __init__.py
    ├── test_language_detection.py  # Language registry, scripts, code-switching, uncertainty
    ├── test_intent_router.py       # Cross-lingual intent mapping (ta, en, hi, de, etc.)
    ├── test_memory.py              # SQLite CRUD, settings, and audit logs
    ├── test_provider_fallback.py   # AI provider failure & zero-key offline fallback
    ├── test_configuration.py       # Configuration parsing & whitelist validation
    ├── test_assistant.py           # Core assistant integrations & safeguards
    └── test_voice.py               # STT, TTS & wake-word detection
```

---

## 🚀 Setup & Execution Guide (PowerShell)

### 1. Prerequisites
- **Windows 11 (64-bit)**
- **Python 3.12 (64-bit)**

### 2. Virtual Environment Setup
Open PowerShell in the workspace root:

```powershell
# Create Python 3.12 virtual environment
py -3.12 -m venv .venv

# Activate the virtual environment
.\.venv\Scripts\Activate.ps1
```

### 3. Install Dependencies
```powershell
pip install -r requirements.txt
```

### 4. Configure Environment
```powershell
Copy-Item .env.example .env
```
Customize `.env` with your preferred AI engine (`ollama`, `mock`, `openai`, `groq`). Real API keys are optional.

---

## 💻 Running JARVIS

### Holographic Desktop GUI Mode (Default)
```powershell
.\.venv\Scripts\python.exe main.py
```
*(or explicitly: `.\.venv\Scripts\python.exe main.py --gui`)*

### Interactive Terminal HUD (CLI Mode)
```powershell
.\.venv\Scripts\python.exe main.py --cli
```

### Subsystem Health Diagnostics & Self-Test
Verify all subroutines, database connectivity, and hardware:
```powershell
.\.venv\Scripts\python.exe main.py --check
```

### Direct Terminal Query Execution
```powershell
# English
.\.venv\Scripts\python.exe main.py --query "what time is it"

# Tamil / Tanglish Code-Switching
.\.venv\Scripts\python.exe main.py --query "Notepad open pannu"
.\.venv\Scripts\python.exe main.py --query "வணக்கம் ஜார்விஸ்"

# German
.\.venv\Scripts\python.exe main.py --query "Öffne Calculator"

# Hindi
.\.venv\Scripts\python.exe main.py --query "नोटपैड खोलो"

# Note Taking
.\.venv\Scripts\python.exe main.py --query "take a note: review quantum AI deployment at 4 PM"

# Sensitive Action (Prompts for confirmation)
.\.venv\Scripts\python.exe main.py --query "shutdown system"
```

---

## 🧪 Automated Testing

Run the full automated test suite:
```powershell
.\.venv\Scripts\python.exe -m unittest discover tests -v
```
**Test Result**: **35 / 35 tests passed (100% success rate)**.

---

## 📋 Manual Test Checklist Across All 10 Languages

| # | Scenario | Test Input | Expected Behavior | Status |
|---|---|---|---|---|
| 1 | English Response | `"Hey Jarvis what time is it"` | Reports time in English | ✅ Verified |
| 2 | Tamil Response | `"வணக்கம் ஜார்விஸ்"` | Responds naturally in Tamil | ✅ Verified |
| 3 | Tamil-English Code-Switching | `"Notepad open pannu"` | Identifies Tamil intent, launches Notepad | ✅ Verified |
| 4 | Hindi Response | `"नमस्ते जार्विस"` | Responds in Hindi | ✅ Verified |
| 5 | Hindi Intent | `"नोटपैड खोलो"` | Resolves canonical open_notepad, launches Notepad | ✅ Verified |
| 6 | German Intent | `"Öffne Notepad"` | Resolves canonical open_notepad, launches Notepad | ✅ Verified |
| 7 | German Query | `"Welches Datum haben wir"` | Reports date in German | ✅ Verified |
| 8 | Japanese Greeting | `"ジャーヴィス こんにちは"` | Detects Japanese script, responds in Japanese | ✅ Verified |
| 9 | Translation Request | `"translate 'hello' to Japanese"` | Resolves translate_text intent to Japanese | ✅ Verified |
| 10| Zero API Key Startup | Set `JARVIS_LLM_PROVIDER="mock"` | 100% offline local rule-based intelligence | ✅ Verified |
| 11| Sensitive Action Safeguard | `"shutdown system"` | Gated by confirmation prompt (`yes`/`no`) | ✅ Verified |
| 12| Stop Speaking | `"silence"`, `"stop speaking"` | Halts speech synthesis immediately | ✅ Verified |
