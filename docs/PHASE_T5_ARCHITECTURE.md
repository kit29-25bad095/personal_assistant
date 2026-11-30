# Phase T5: Intelligent Task Planner Architecture & Specification

## 1. Architectural Overview

The Phase T5 planning engine transforms natural language goals into validated, dependency-ordered, risk-classified `TaskPlan` structures.

```
+-----------------------------------------------------------------------------------------+
|                                    USER OBJECTIVE                                       |
|                       "Open Notepad, write notes and save"                              |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                                   ObjectiveParser                                       |
|  - Normalizes goal string & detects primary intent (document, inspection, etc.)         |
|  - Extracts entities & flags vague/ambiguous goals with NEEDS_CLARIFICATION             |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                                   PlanningPolicy                                        |
|  - Enforces boundary rules, rejects prohibited activity (formatting, credential theft)   |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                                     PlanBuilder                                         |
|  - Decomposes goal into discrete atomic PlanSteps                                       |
|  - Discovers real tools from ToolRegistry via ToolSelector                              |
|  - Analyzes risk & approval requirements via RiskAnalyzer                               |
|  - Builds directed dependency graph via DependencyResolver                              |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                                    PlanValidator                                        |
|  - Validates DAG cycle freedom via Kahn's topological sort algorithm                    |
|  - Checks tool availability, argument schemas, step ID uniqueness, and size limits      |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                                    PlanVerifier                                         |
|  - Checks plan feasibility, relevance to objective, and verification strategies         |
|  - Emits limitations if irreversible operations exceed safety thresholds                |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                                   TaskPlan Output                                       |
|  - Typed, versioned plan proposal ready for user review or future execution engine      |
+-----------------------------------------------------------------------------------------+
```

---

## 2. Core Subsystem Responsibilities

1. **`TaskPlanner`** (`jarvis/planner/task_planner.py`): Public coordinator orchestrating parsing, policy checks, plan generation, validation, verification, and replanning.
2. **`ObjectiveParser`** (`jarvis/planner/objective_parser.py`): Extracts intent, target entities, and detects ambiguity.
3. **`ToolSelector`** (`jarvis/planner/tool_selector.py`): Resolves tools against `ToolRegistry` and validates parameter schemas.
4. **`RiskAnalyzer`** (`jarvis/planner/risk_analyzer.py`): Computes step-level and aggregate plan risk tiers (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`) and identifies approval requirements.
5. **`DependencyResolver`** (`jarvis/planner/dependency_resolver.py`): Constructs dependency graphs and performs topological sort and cycle detection.
6. **`PlanBuilder`** (`jarvis/planner/plan_builder.py`): Converts decomposed goals into structured `PlanStep` sequences.
7. **`PlanValidator`** (`jarvis/planner/plan_validator.py`): Enforces structural integrity, non-zero step counts, and tool schema compliance.
8. **`PlanVerifier`** (`jarvis/planner/plan_verifier.py`): Assesses plan feasibility, expected outcomes, and verification strategies.
9. **`Replanner`** (`jarvis/planner/replanner.py`): Produces incremented plan revisions when constraints change without autonomous execution loops.
10. **`PlanningPolicy`** (`jarvis/planner/planning_policy.py`): Enforces hard bounds on step count and rejects prohibited actions.
