# Phase T5: Intelligent Task Planner Audit & Capability Assessment

## 1. Executive Summary

This audit assesses the planning requirements, language parsing capabilities, tool inventory, DAG dependency mechanics, and risk boundaries for the Phase T5 Intelligent Task Planner in Personal JARVIS.

- **Baseline Tests (Phases T1-T4)**: 129 tests passing
- **Target Subsystem**: `jarvis/planner/`
- **Scope**: Converting high-level user objectives into structured, dependency-ordered, risk-analyzed, and validated plans without autonomous execution (execution belongs to Phase T6).
- **Tool Catalog**: 20+ tools across standard utilities (`open_notepad`, `set_reminder`, `add_note`, `system_status`) and desktop computer-use tools (`desktop_observe`, `desktop_type_text`, `desktop_click`, `desktop_focus_window`, etc.).

---

## 2. Technical Findings & Architectural Audit

### 2.1 Objective Parsing & Intent Extraction
- **Goal Decomposition**: High-level natural language goals (e.g. "Open Notepad, write my meeting notes and save them in Documents") are decomposed into structured atomic actions.
- **Ambiguity Detection**: Vague directives ("do it", "fix this", "run") are flagged with `NEEDS_CLARIFICATION` status, preventing speculative or hallucinated plans.
- **Multilingual Support**: Supports English, Tamil, Hindi, Tanglish, and Hinglish intent keywords.

### 2.2 Tool Registry Discovery
- **Anti-Hallucination**: `ToolSelector` directly queries the active `ToolRegistry` instance. Steps requesting uninstalled or non-existent tools are explicitly marked `UNSUPPORTED`.
- **Parameter Validation**: Tool inputs are checked against registered argument schemas prior to plan finalization.

### 2.3 Dependency Graph & Cycle Detection
- **Directed Acyclic Graph (DAG)**: Steps are modeled as nodes with prerequisite edges in `PlanDependencyGraph`.
- **Topological Sorting**: Uses Kahn's algorithm for linear ordering and immediate `DependencyCycleError` detection.

### 2.4 Risk Tiering & Authorization Alignment
- **Integration with SecurityGate**: High-risk steps (file deletion, system modification, credential workflows) are flagged with `requires_approval=True` and specific approval rationales.
- **Prohibited Sequences**: Objectives requesting prohibited system tasks (antivirus bypass, disk formatting, password harvesting) are rejected at the planning boundary.
