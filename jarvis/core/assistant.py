"""Master Assistant Coordinator for JARVIS.

Integrates AI reasoning providers, multilingual intent routing,
Windows automation safeguards, SQLite persistence, and voice capabilities.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from jarvis.agent.context_builder import ContextBuilder
from jarvis.agent.orchestrator import AgentOrchestrator, OrchestratorResult
from jarvis.agent.standard_tools import register_standard_tools
from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.ai.base import BaseLLMProvider, LLMResponse
from jarvis.ai.cloud_provider import OpenAICompatibleProvider
from jarvis.ai.local_provider import LocalRuleBasedProvider, OllamaProvider
from jarvis.automation.permissions import PendingConfirmationAction, SecurityGate
from jarvis.automation.windows_actions import WindowsActionManager
from jarvis.config import JarvisConfig, get_default_config
from jarvis.core.command_registry import CommandRegistry
from jarvis.core.conversation_manager import ConversationManager
from jarvis.core.date_parser import parse_reminder_expression
from jarvis.core.intent_router import IntentRouter, RoutedIntent
from jarvis.core.lifecycle import (
    LifecycleState,
    LifecycleTracker,
    collect_system_diagnostics,
    correlation_scope,
)
from jarvis.core.reminder_scheduler import ReminderScheduler
from jarvis.languages.policies import LanguagePolicyManager, LanguagePolicyResult
from jarvis.languages.registry import LanguageInfo, LanguageRegistry
from jarvis.memory.database import DatabaseManager
from jarvis.memory.repository import MemoryRepository
from jarvis.utils.diagnostics import get_system_vitals
from jarvis.voice.audio_input import AudioInputWorker
from jarvis.voice.language_detection import DetectionResult, LanguageDetectionService
from jarvis.voice.speech_recognition import STTResult, SpeechRecognizer
from jarvis.voice.speech_synthesis import SpeechSynthesizer
from jarvis.voice.state_machine import VoiceState, VoiceStateMachine
from jarvis.voice.wake_word import WakeWordService

logger = logging.getLogger("jarvis.core.assistant")


@dataclass
class AssistantResult:
    """Master response package from JARVIS processing."""

    text: str
    response_language: str
    detected_language: str
    confidence: float
    is_code_switched: bool
    requires_confirmation: bool = False
    pending_action: Optional[PendingConfirmationAction] = None
    action_executed: Optional[str] = None
    provider_name: str = "mock"
    plan: Optional[Any] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def language(self) -> str:
        """Convenience alias for response_language."""
        return self.response_language


class JarvisAssistant:
    """The central intelligence and command coordinator for JARVIS."""

    def __init__(self, config: Optional[JarvisConfig] = None) -> None:
        self.config = config or get_default_config()
        self._lifecycle = LifecycleTracker()
        self._stop_lock = threading.Lock()
        self._listeners_lock = threading.Lock()
        self.notification_listeners: List[Callable[[Dict[str, Any]], None]] = []
        try:
            self._init_subsystems()
            self._lifecycle.transition(LifecycleState.READY)
        except Exception:
            self.stop()
            raise

    def _init_subsystems(self) -> None:
        # Database & Memory
        self.db = DatabaseManager(self.config.db_path)
        self.memory = MemoryRepository(self.db)
        self.conv_manager = ConversationManager(self.memory)

        from jarvis.memory.memory_policy import MemoryPolicyConfig
        from jarvis.memory.memory_service import MemoryService

        mem_policy_cfg = MemoryPolicyConfig(
            default_temp_ttl_hours=self.config.memory_temp_ttl_hours,
            episodic_archive_days=self.config.memory_episodic_archive_days,
            max_context_chars=self.config.memory_max_context_chars,
            max_context_memories=self.config.memory_max_context_items,
        )
        self.memory_service = MemoryService(
            db=self.db,
            legacy_memory=self.memory,
            policy_config=mem_policy_cfg,
            ollama_base_url=self.config.ollama_base_url,
            embedding_model=self.config.ollama_embedding_model,
            semantic_enabled=self.config.memory_semantic_enabled,
        )
        self.memory_service.start(run_initial_maintenance=True)

        # Languages & Policies
        self.policy_manager = LanguagePolicyManager(
            default_fallback=self.config.fallback_language
        )
        saved_pref = self.memory.get_setting("preferred_language")
        if saved_pref:
            self.policy_manager.set_preferred_language(saved_pref)

        # Intent Routing & Automation
        self.router = IntentRouter()
        self.actions = WindowsActionManager()
        self.security = SecurityGate(
            allowed_apps=self.config.allowed_app_names,
            require_confirmation=self.config.require_confirmation,
            timeout_seconds=self.config.confirmation_timeout_seconds,
        )

        # Voice Subsystems
        self.language_detector = LanguageDetectionService(
            default_language=self.config.default_language
        )
        self.recognizer = SpeechRecognizer(
            model_size=self.config.whisper_model_size,
            device=self.config.whisper_device,
            compute_type=self.config.whisper_compute_type,
            detector=self.language_detector,
        )
        self.synthesizer = SpeechSynthesizer(
            engine_type=self.config.tts_engine,
            rate=self.config.tts_rate,
            volume=self.config.tts_volume,
        )
        self.wake_service = WakeWordService(self.config.wake_word)
        self.audio_worker = AudioInputWorker(sample_rate=self.config.whisper_sample_rate)
        self.voice_state = VoiceStateMachine(initial_state=VoiceState.IDLE)

        # AI Reasoning Providers
        self.providers: Dict[str, BaseLLMProvider] = {
            "mock": LocalRuleBasedProvider(),
            "ollama": OllamaProvider(
                base_url=self.config.ollama_base_url,
                model=self.config.ollama_model,
            ),
        }
        if self.config.openai_api_key:
            self.providers["openai"] = OpenAICompatibleProvider(
                api_key=self.config.openai_api_key,
                base_url=self.config.openai_base_url,
                model=self.config.openai_model,
                provider_name="openai",
            )
        if self.config.groq_api_key:
            self.providers["groq"] = OpenAICompatibleProvider(
                api_key=self.config.groq_api_key,
                base_url="https://api.groq.com/openai/v1",
                model=self.config.groq_model,
                provider_name="groq",
            )

        # Reminder Background Scheduler
        self.scheduler = ReminderScheduler(
            repository=self.memory,
            on_reminder_due=self._handle_reminder_due,
        )
        self.scheduler.start()

        # Agent Orchestrator Subsystem (Phase T1 & T4)
        self.tool_registry = ToolRegistry()
        register_standard_tools(self.tool_registry, self)
        from jarvis.computer.computer_controller import ComputerController
        from jarvis.computer.tools import register_computer_tools
        self.computer = ComputerController(
            security_gate=self.security,
            allowed_apps=list(self.config.allowed_app_names),
        )
        register_computer_tools(self.tool_registry, self)
        self.context_builder = ContextBuilder(
            memory=self.memory,
            conv_manager=self.conv_manager,
            memory_service=self.memory_service,
        )

        # Intelligent Task Planner (Phase T5)
        from jarvis.planner.task_planner import TaskPlanner
        self.planner = TaskPlanner(tool_registry=self.tool_registry)

        # Durable Task Execution Engine (Phase T6) & Unified Central Security (Phase T11)
        from jarvis.computer.emergency_stop import EmergencyStop
        from jarvis.execution.execution_manager import ExecutionManager
        from jarvis.execution.execution_policy import ExecutionPolicy
        from jarvis.security.authorization_service import CentralAuthorizationService

        self.emergency_stop = EmergencyStop(
            isolated=True,
            external_check=lambda: self.computer.safety_policy.is_emergency_stopped,
        )
        self.emergency_stop.register_listener(lambda _reason: self.computer.emergency_stop())
        self.authorization_service = CentralAuthorizationService(
            db=self.db,
            emergency_stop=self.emergency_stop,
            security_gate=self.security,
        )
        self.tool_registry.attach_authorization_service(self.authorization_service)
        self.computer.safety_policy.authorization_service = self.authorization_service

        # Distributed Identity & Device Registry Foundation (Phase T15 Gate 2; offline-safe, 0 sockets)
        from jarvis.distributed.registry import DeviceRegistry
        self.device_registry = DeviceRegistry(
            db=self.db,
            audit_repo=self.authorization_service.repository,
            authorization_service=self.authorization_service,
        )
        self.distributed_transport_server = None
        self.pairing_service = None
        self.discovery_service = None
        from jarvis.distributed.security.audit_repository import DistributedAuditRepository
        self.distributed_audit = DistributedAuditRepository(
            db=self.db,
            t11_repo=self.authorization_service.repository,
        )
        self.distributed_authorization = None
        from jarvis.distributed.execution.models import RemoteExecutionConfig
        from jarvis.distributed.execution.repository import DistributedTaskRepository
        self.remote_execution_config = RemoteExecutionConfig.from_jarvis_config(self.config)
        self.distributed_task_repository = DistributedTaskRepository(
            self.db,
            history_retention=self.remote_execution_config.history_retention,
        )
        self.distributed_task_coordinator = None
        self.remote_worker_executor = None
        from jarvis.distributed.sync.sync_models import SyncConfig
        from jarvis.distributed.sync.sync_repository import DistributedSyncRepository
        self.distributed_sync_config = SyncConfig.from_jarvis_config(self.config)
        self.distributed_sync_repository = DistributedSyncRepository(self.db, default_role="HUB")
        self.distributed_sync_engine = None
        from jarvis.distributed.scheduling.schedule_models import DistributedSchedulingConfig
        from jarvis.distributed.scheduling.schedule_repository import DistributedScheduleRepository
        self.distributed_scheduling_config = DistributedSchedulingConfig.from_jarvis_config(self.config)
        self.distributed_schedule_repository = DistributedScheduleRepository(self.db)
        self.distributed_schedule_engine = None

        self.execution_policy = ExecutionPolicy()
        self.execution_manager = ExecutionManager(
            db=self.db,
            tool_registry=self.tool_registry,
            security_gate=self.security,
            policy=self.execution_policy,
            emergency_stop=self.emergency_stop,
            authorization_service=self.authorization_service,
        )

        # Persistent Advanced Scheduler Subsystem (Phase T7)
        from jarvis.scheduler.scheduler_service import SchedulerService
        self.scheduler_service = SchedulerService(
            db=self.db,
            planner=self.planner,
            execution_manager=self.execution_manager,
            emergency_stop=self.emergency_stop,
            on_reminder_due=self._handle_reminder_due,
            authorization_service=self.authorization_service,
        )
        self.scheduler_service.start()

        # Proactive Monitoring & Intelligence Subsystem (Phase T8)
        from jarvis.monitoring.monitoring_service import MonitoringService
        self.monitoring_service = MonitoringService(
            db=self.db,
            planner=self.planner,
            execution_manager=self.execution_manager,
            execution_events=self.execution_manager.events,
            schedule_events=self.scheduler_service.events,
            allowed_apps=self.config.allowed_app_names,
            emergency_stop=self.emergency_stop,
            on_hud_notify=self._handle_monitoring_notification,
            on_voice_speak=lambda msg: self.synthesizer.speak(msg, async_mode=True),
            is_voice_speaking=lambda: bool(self.synthesizer.is_speaking),
        )
        self.monitoring_service.start()

        # Wire Phase T9 reference listeners into T6 Execution, T7 Scheduler & T8 Monitoring
        self.memory_service.attach_t6_execution(self.execution_manager.events)
        self.memory_service.attach_t7_scheduler(self.scheduler_service.events)
        self.memory_service.attach_t8_monitoring(self.monitoring_service.events)

        # Tool Ecosystem & Extensible Integrations Subsystem (Phase T10)
        from jarvis.integrations.integration_service import IntegrationService
        approved_dirs = [
            Path(p.strip())
            for p in (self.config.integrations_approved_dirs_str or "").split(";")
            if p.strip()
        ] or None
        self.integration_service = IntegrationService(
            db=self.db,
            tool_registry=self.tool_registry,
            security_gate=self.security,
            emergency_stop=self.emergency_stop,
            windows_actions=self.actions,
            monitoring_service=self.monitoring_service,
            memory_service=self.memory_service,
            approved_roots=approved_dirs,
            n8n_base_url=self.config.n8n_base_url,
            n8n_enabled=self.config.n8n_enabled,
            allowed_apps=self.config.allowed_app_names,
            authorization_service=self.authorization_service,
        )
        self.integration_service.start()

        self.orchestrator = AgentOrchestrator(
            tool_registry=self.tool_registry,
            context_builder=self.context_builder,
            intent_router=self.router,
            security_gate=self.security,
            memory=self.memory,
            conv_manager=self.conv_manager,
            policy_manager=self.policy_manager,
            providers=self.providers,
            get_active_provider_name=self.get_active_provider_name,
            max_input_length=8000,
            authorization_service=self.authorization_service,
        )

    @property
    def lifecycle_state(self) -> LifecycleState:
        """Current assistant lifecycle state."""
        return self._lifecycle.state

    def get_system_diagnostics(self, probe_providers: bool = False) -> Dict[str, Any]:
        """Collect unified diagnostics across all T0-T11 subsystems."""
        return collect_system_diagnostics(self, probe_providers=probe_providers)

    def register_notification_listener(self, listener: Callable[[Dict[str, Any]], None]) -> None:
        """Register a callback (e.g. GUI signal) for real-time due reminders and system alerts."""
        with self._listeners_lock:
            if listener not in self.notification_listeners:
                self.notification_listeners.append(listener)

    def unregister_notification_listener(self, listener: Callable[[Dict[str, Any]], None]) -> None:
        """Unregister a previously registered notification callback idempotently."""
        with self._listeners_lock:
            try:
                self.notification_listeners.remove(listener)
            except ValueError:
                pass

    def execute_plan(self, plan: Any, execute_async: bool = False) -> Any:
        """Execute a validated TaskPlan through the durable execution engine."""
        if not self._lifecycle.is_accepting_work():
            raise RuntimeError(
                f"Cannot execute plan while assistant lifecycle is '{self._lifecycle.state.value}'."
            )
        with correlation_scope(prefix="exec"):
            return self.execution_manager.submit_plan(plan, execute_async=execute_async)

    def stop(self) -> None:
        """Cleanly and idempotently shutdown all background services in dependency order."""
        with self._stop_lock:
            if self._lifecycle.state in (LifecycleState.STOPPING, LifecycleState.STOPPED):
                return
            self._lifecycle.transition(LifecycleState.STOPPING)

            try:
                if hasattr(self, "remote_worker_executor") and self.remote_worker_executor is not None:
                    try:
                        self.remote_worker_executor.stop(timeout=2.0)
                    except Exception as e:
                        logger.debug(f"Error stopping remote worker executor: {e}")
                if hasattr(self, "discovery_service") and self.discovery_service is not None:
                    try:
                        self.discovery_service.stop(timeout=2.0)
                    except Exception as e:
                        logger.debug(f"Error stopping discovery service: {e}")
                if hasattr(self, "pairing_service") and self.pairing_service is not None:
                    try:
                        self.pairing_service.stop()
                    except Exception as e:
                        logger.debug(f"Error stopping pairing service: {e}")
                if hasattr(self, "distributed_transport_server") and self.distributed_transport_server is not None:
                    try:
                        self.distributed_transport_server.stop(timeout=2.0)
                    except Exception as e:
                        logger.debug(f"Error stopping distributed transport server: {e}")
                if hasattr(self, "integration_service") and self.integration_service is not None:
                    try:
                        self.integration_service.stop(timeout=3.0)
                    except Exception as e:
                        logger.debug(f"Error stopping integration service: {e}")
                if hasattr(self, "memory_service") and self.memory_service is not None:
                    try:
                        self.memory_service.stop(timeout=3.0)
                    except Exception as e:
                        logger.debug(f"Error stopping memory service: {e}")
                if hasattr(self, "monitoring_service") and self.monitoring_service is not None:
                    try:
                        self.monitoring_service.stop(timeout=3.0)
                    except Exception as e:
                        logger.debug(f"Error stopping monitoring service: {e}")
                if hasattr(self, "scheduler_service") and self.scheduler_service is not None:
                    try:
                        self.scheduler_service.stop(timeout=3.0)
                    except Exception as e:
                        logger.debug(f"Error stopping scheduler service: {e}")
                if hasattr(self, "scheduler") and self.scheduler is not None:
                    try:
                        self.scheduler.stop()
                    except Exception as e:
                        logger.debug(f"Error stopping reminder scheduler: {e}")
                if hasattr(self, "execution_manager") and self.execution_manager is not None:
                    try:
                        self.execution_manager.stop(timeout=2.0)
                    except Exception as e:
                        logger.debug(f"Error stopping execution manager: {e}")
                if hasattr(self, "audio_worker") and self.audio_worker is not None:
                    try:
                        self.audio_worker.stop_recording()
                    except Exception as e:
                        logger.debug(f"Error stopping audio worker: {e}")
                if hasattr(self, "synthesizer") and self.synthesizer is not None:
                    try:
                        if hasattr(self.synthesizer, "shutdown"):
                            self.synthesizer.shutdown(timeout=2.0)
                        else:
                            self.synthesizer.stop_speaking()
                    except Exception as e:
                        logger.debug(f"Error stopping speech synthesizer: {e}")
                if hasattr(self, "voice_state") and self.voice_state is not None:
                    self.voice_state.force_state(VoiceState.IDLE)
                if hasattr(self, "computer") and self.computer is not None:
                    try:
                        self.computer.emergency_stop()
                        if hasattr(self.computer, "screenshot_service"):
                            self.computer.screenshot_service.cleanup_all()
                    except Exception as e:
                        logger.debug(f"Error stopping computer controller: {e}")
            finally:
                self._lifecycle.transition(LifecycleState.STOPPED)

    def _handle_monitoring_notification(self, payload: Dict[str, Any]) -> None:
        """Forward proactive monitoring alert locally to UI notification listeners."""
        enriched = dict(payload)
        enriched.setdefault("kind", "monitoring_alert")
        with self._listeners_lock:
            listeners = list(self.notification_listeners)
        for listener in listeners:
            try:
                listener(enriched)
            except Exception as exc:
                logger.error(f"Monitoring notification listener error: {exc}")

    def _handle_reminder_due(self, reminder: Dict[str, Any]) -> None:
        """Process a due reminder: trigger voice alert and notify UI listeners."""
        msg = reminder.get("message", "Task")
        is_overdue = reminder.get("is_overdue", False)
        if is_overdue:
            announcement = f"Sir, you have an overdue reminder: {msg}."
        else:
            announcement = f"Sir, a reminder: {msg}."

        try:
            self.synthesizer.speak(announcement, async_mode=True)
        except Exception as exc:
            logger.error(f"Speech announcement failed for reminder #{reminder.get('id')}: {exc}")

        enriched = dict(reminder)
        enriched.setdefault("kind", "reminder")
        with self._listeners_lock:
            listeners = list(self.notification_listeners)
        for listener in listeners:
            try:
                listener(enriched)
            except Exception as exc:
                logger.error(f"Notification listener error: {exc}")

    @property
    def pending_action(self) -> Optional[PendingConfirmationAction]:
        return self.security.pending_action

    @pending_action.setter
    def pending_action(self, val: Optional[PendingConfirmationAction]) -> None:
        self.security.pending_action = val

    def launch_application(self, app_alias: str) -> Tuple[bool, str]:
        """Validate against allowlist and launch application."""
        if not self.security.is_app_allowed(app_alias):
            self.memory.log_audit(
                action_type="app_launch",
                command=app_alias,
                status="blocked",
                details="Not in allowlist",
            )
            return False, f"Application '{app_alias}' is not in the authorized applications whitelist."
        success, msg = self.actions.launch_application(app_alias)
        self.memory.log_audit(
            action_type="app_launch",
            command=app_alias,
            status="executed" if success else "error",
            details=msg,
        )
        return success, msg

    def get_active_provider_name(self) -> str:
        """Probe and return the active, responsive intelligence provider."""
        desired = self.config.llm_provider
        if desired in self.providers and self.providers[desired].is_available():
            return desired
        if self.providers["ollama"].is_available():
            return "ollama"
        if "groq" in self.providers and self.providers["groq"].is_available():
            return "groq"
        if "openai" in self.providers and self.providers["openai"].is_available():
            return "openai"
        return "mock"

    # -------------------------------------------------------------------------
    # Main Query Processing Pipeline
    # -------------------------------------------------------------------------

    def plan(
        self,
        objective: str,
        context: Optional[Dict[str, Any]] = None,
        language: str = "en",
    ) -> AssistantResult:
        """Generate a structured, validated TaskPlan from an objective without executing it."""
        if not self._lifecycle.is_accepting_work():
            return AssistantResult(
                text=f"Cannot create plan: assistant is currently '{self._lifecycle.state.value}'.",
                response_language=language,
                detected_language=language,
                confidence=1.0,
                is_code_switched=False,
                action_executed="lifecycle_rejected",
            )

        with correlation_scope(prefix="plan") as cid:
            task_plan = self.planner.plan_objective(
                raw_objective=objective,
                context=context,
                language_code=language,
            )

            # Build formatted presentation for UI & user
            lines = [
                f"📋 **JARVIS PLAN PROPOSAL: {task_plan.summary}**",
                f"• **Status**: `{task_plan.status.value}` | **Overall Risk**: `{task_plan.risk_summary.overall_risk.value}`",
                f"• **Approval Required**: {'YES' if task_plan.risk_summary.approval_required else 'NO'}",
                f"• **Expected Final Outcome**: {task_plan.expected_final_outcome}",
                "\n**Planned Steps:**",
            ]
            for s in task_plan.steps:
                dep_str = f" (after {', '.join(s.dependencies)})" if s.dependencies else ""
                appr_str = " ⚠️ [Requires Approval]" if s.requires_approval else ""
                lines.append(f"{s.sequence}. **{s.title}** [{s.tool_name or 'unassigned'}]{dep_str}{appr_str} - {s.expected_outcome}")

            if task_plan.validation_result and task_plan.validation_result.warnings:
                lines.append(f"\n⚠️ **Warnings**: {', '.join(task_plan.validation_result.warnings)}")

            reply_text = "\n".join(lines)
            return AssistantResult(
                text=reply_text,
                response_language=language,
                detected_language=language,
                confidence=1.0,
                is_code_switched=False,
                requires_confirmation=task_plan.risk_summary.approval_required,
                plan=task_plan,
                action_executed="task_plan_generated",
                metadata={"correlation_id": cid},
            )

    def process(
        self,
        user_input: str | Path,
        session_id: str = "default",
        force_language: Optional[str] = None,
    ) -> AssistantResult:
        """End-to-end execution pipeline for text or audio input."""
        if not self._lifecycle.is_accepting_work():
            return AssistantResult(
                text=f"Assistant lifecycle is '{self._lifecycle.state.value}'; cannot process request.",
                response_language=force_language or "en",
                detected_language=force_language or "en",
                confidence=1.0,
                is_code_switched=False,
                action_executed="lifecycle_rejected",
            )

        with correlation_scope(prefix="req") as cid:
            return self._process_with_correlation(
                user_input=user_input,
                session_id=session_id,
                force_language=force_language,
                correlation_id=cid,
            )

    def _process_with_correlation(
        self,
        user_input: str | Path,
        session_id: str,
        force_language: Optional[str],
        correlation_id: str,
    ) -> AssistantResult:
        # 1. Speech Recognition / Text Input Pipeline
        is_audio = isinstance(user_input, Path) or (
            isinstance(user_input, str)
            and Path(user_input).is_file()
            and Path(user_input).suffix.lower() in (".wav", ".mp3", ".ogg", ".flac")
        )

        if is_audio:
            if hasattr(self, "voice_state"):
                self.voice_state.force_state(VoiceState.TRANSCRIBING)
            try:
                stt: STTResult = self.recognizer.transcribe_file(
                    user_input, force_language=force_language
                )
            except Exception as exc:
                self._lifecycle.record_error(
                    subsystem="voice_stt",
                    message=str(exc),
                    code="STT_TRANSCRIBE_ERROR",
                    correlation_id=correlation_id,
                )
                if hasattr(self, "voice_state"):
                    self.voice_state.force_state(VoiceState.IDLE)
                return AssistantResult(
                    text="Speech recognition encountered an audio/timeout issue, Sir. Text commands remain operational.",
                    response_language=force_language or "en",
                    detected_language=force_language or "en",
                    confidence=0.0,
                    is_code_switched=False,
                    action_executed="stt_error_recovered",
                    metadata={"correlation_id": correlation_id, "error_code": "STT_TRANSCRIBE_ERROR"},
                )
            raw_text = stt.text
            detected_lang = stt.detected_language
            confidence = stt.confidence
            is_code_switched = stt.is_code_switched
            sec_lang = stt.secondary_language
        else:
            raw_text = str(user_input).strip()
            if len(raw_text) > 8000:
                logger.warning("User input length exceeds 8000 characters; rejected.")
                if hasattr(self, "voice_state"):
                    self.voice_state.force_state(VoiceState.IDLE)
                return AssistantResult(
                    text="Request exceeds maximum allowable length of 8000 characters. Please shorten your request.",
                    response_language="en",
                    detected_language="en",
                    confidence=1.0,
                    is_code_switched=False,
                )
            stt = self.recognizer.process_text_fallback(
                raw_text, context_lang=self.policy_manager.last_used_language
            )
            detected_lang = force_language or stt.detected_language
            confidence = stt.confidence
            is_code_switched = stt.is_code_switched
            sec_lang = stt.secondary_language

        # Check wake word
        is_wake, query_body = self.wake_service.check_wake_word(
            raw_text, is_speaking=self.synthesizer.is_speaking
        )
        if is_wake and hasattr(self, "voice_state"):
            self.voice_state.force_state(VoiceState.WAKE_WORD_DETECTED)
        active_query = query_body if is_wake and query_body.strip() else raw_text

        # Delegate to unified Agent Orchestrator (Phase T1)
        if hasattr(self, "voice_state"):
            self.voice_state.force_state(VoiceState.PROCESSING)

        try:
            orch_res = self.orchestrator.process(
                user_query=active_query,
                session_id=session_id,
                force_language=force_language,
                detected_language=detected_lang,
                confidence=confidence,
                is_code_switched=is_code_switched,
                secondary_language=sec_lang,
            )
        except Exception as exc:
            self._lifecycle.record_error(
                subsystem="orchestrator",
                message=str(exc),
                code="ORCHESTRATOR_PROCESS_ERROR",
                correlation_id=correlation_id,
            )
            if hasattr(self, "voice_state"):
                self.voice_state.force_state(VoiceState.IDLE)
            return AssistantResult(
                text="I encountered an internal processing issue while handling that request, Sir. Core subsystems remain online.",
                response_language=force_language or "en",
                detected_language=detected_lang,
                confidence=confidence,
                is_code_switched=is_code_switched,
                action_executed="error_recovered",
                metadata={"correlation_id": correlation_id, "error_code": "ORCHESTRATOR_PROCESS_ERROR"},
            )

        if hasattr(self, "voice_state"):
            if orch_res.requires_confirmation:
                self.voice_state.force_state(VoiceState.WAITING_FOR_APPROVAL)
            else:
                self.voice_state.force_state(VoiceState.IDLE)

        meta = dict(orch_res.metadata) if orch_res.metadata else {}
        meta.setdefault("correlation_id", correlation_id)
        return AssistantResult(
            text=orch_res.text,
            response_language=orch_res.response_language,
            detected_language=orch_res.detected_language,
            confidence=orch_res.confidence,
            is_code_switched=orch_res.is_code_switched,
            requires_confirmation=orch_res.requires_confirmation,
            pending_action=orch_res.pending_action,
            action_executed=orch_res.action_executed,
            provider_name=orch_res.provider_name,
            metadata=meta,
        )

    # -------------------------------------------------------------------------
    # Intent Execution Handler
    # -------------------------------------------------------------------------

    def _execute_intent(
        self, intent: RoutedIntent, language: str, session_id: str
    ) -> Optional[AssistantResult]:
        name = intent.name

        if name == "open_notepad":
            success, msg = self.actions.launch_application("notepad")
            self.memory.log_audit("app_launch", "notepad", "executed" if success else "error")
            return AssistantResult(
                text=msg, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False, action_executed=name
            )

        if name == "open_calculator":
            success, msg = self.actions.launch_application("calc")
            self.memory.log_audit("app_launch", "calc", "executed" if success else "error")
            return AssistantResult(
                text=msg, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False, action_executed=name
            )

        if name == "open_website":
            url = intent.parameters.get("url", "https://google.com")
            success, msg = self.actions.open_website(url)
            self.memory.log_audit("open_website", url, "executed" if success else "error")
            return AssistantResult(
                text=msg, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False, action_executed=name
            )

        if name == "tell_time":
            now = datetime.now().strftime("%I:%M %p")
            if language == "ta":
                msg = f"தற்போதைய நேரம்: {now}."
            elif language == "hi":
                msg = f"वर्तमान समय {now} है।"
            else:
                msg = f"The current time is {now}, Sir."
            return AssistantResult(text=msg, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False)

        if name == "tell_date":
            today = datetime.now().strftime("%A, %B %d, %Y")
            if language == "ta":
                msg = f"இன்றைய தேதி: {today}."
            elif language == "hi":
                msg = f"आज की तारीख {today} है।"
            else:
                msg = f"Today is {today}, Sir."
            return AssistantResult(text=msg, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False)

        if name == "save_note":
            content = intent.parameters.get("content", "")
            if content:
                nid = self.memory.save_note(content=content)
                reply = f"Note #{nid} saved and stored in persistent memory: '{content}'"
                if language == "ta":
                    reply = f"குறிப்பு #{nid} நினைவகத்தில் சேமிக்கப்பட்டது: '{content}'"
                elif language == "hi":
                    reply = f"नोट #{nid} मेमोरी में सहेजा गया: '{content}'"
                return AssistantResult(text=reply, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False, action_executed="add_note")

        if name == "retrieve_notes":
            notes = self.memory.list_notes(limit=5)
            if not notes:
                reply = "You have no notes stored currently, Sir."
            else:
                formatted = "\n".join([f"• [{n['id']}] {n['title']}: {n['content'][:50]}" for n in notes])
                reply = f"Stored notes in persistent memory:\n{formatted}"
            return AssistantResult(text=reply, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False)

        if name == "translate_text":
            phrase = intent.parameters.get("text", "")
            tgt = intent.parameters.get("target_language", "english")
            reply = f"Translation request for '{phrase}' into {tgt.capitalize()} processed."
            return AssistantResult(text=reply, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False)

        if name == "stop_speaking":
            self.synthesizer.stop_speaking()
            return AssistantResult(text="Speech output silenced, Sir.", response_language=language, detected_language=language, confidence=1.0, is_code_switched=False)

        if name == "system_status":
            vitals = get_system_vitals()
            provider_active = self.get_active_provider_name()
            reply = (
                f"JARVIS System Vitals:\n"
                f"• Platform: {vitals['os']}\n"
                f"• Active AI Engine: {provider_active.upper()}\n"
                f"• Free Disk Space: {vitals['disk_free_gb']} GB\n"
                f"• Memory Available: {vitals['memory_free_gb']} GB ({vitals['memory_percent']}% utilized)\n"
                f"• CPU Load: {vitals['cpu_percent']}%\n"
                f"All security barriers and subsystems are operational."
            )
            return AssistantResult(text=reply, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False)

        if name == "show_help":
            reply = (
                "JARVIS Capabilities:\n"
                "• Open Apps: 'open notepad', 'open calculator', 'Notepad open pannu'\n"
                "• Developer Agent: 'start developer', 'code <task>'\n"
                "• System Cache: 'clean cache'\n"
                "• Time/Date: 'what time is it', 'இன்றைய தேதி என்ன'\n"
                "• Notes: 'take a note: ...', 'show notes'\n"
                "• System Vitals: 'system status'\n"
                "• Languages: Tamil, English, Hindi, Telugu, Malayalam, Kannada, German, French, Spanish, Japanese."
            )
            return AssistantResult(text=reply, response_language=language, detected_language=language, confidence=1.0, is_code_switched=False)

        if name == "create_reminder":
            raw_query = intent.parameters.get("raw_query") or intent.parameters.get("body") or intent.matched_phrase
            parse_res = parse_reminder_expression(raw_query)

            if parse_res.is_ambiguous:
                prompt_msg = parse_res.clarification_prompt or "When would you like to be reminded?"
                if language == "ta":
                    prompt_msg = "எப்போது உங்களுக்கு நினைவூட்ட வேண்டும்? நேரத்தைக் குறிப்பிடவும் (எ.கா: '30 நிமிடங்களில்' அல்லது 'மாலை 6 மணிக்கு')."
                elif language == "hi":
                    prompt_msg = "आपको कब याद दिलाना है? कृपया समय बताएं (जैसे: '30 मिनट में' या 'शाम 6 बजे')।"
                return AssistantResult(
                    text=prompt_msg,
                    response_language=language,
                    detected_language=language,
                    confidence=1.0,
                    is_code_switched=False,
                )

            if not parse_res.is_valid:
                return AssistantResult(
                    text=parse_res.error_message or "Could not schedule reminder.",
                    response_language=language,
                    detected_language=language,
                    confidence=1.0,
                    is_code_switched=False,
                )

            remind_iso = parse_res.target_datetime_utc.isoformat()
            remind_id = self.memory.add_reminder(message=parse_res.clean_message, remind_at_iso=remind_iso)

            reply = f"Reminder #{remind_id} scheduled for {parse_res.local_display_time}: '{parse_res.clean_message}'."
            if language == "ta":
                reply = f"நினைவூட்டல் #{remind_id} ({parse_res.local_display_time}) அமைக்கப்பட்டது: '{parse_res.clean_message}'."
            elif language == "hi":
                reply = f"रिमाइंडर #{remind_id} ({parse_res.local_display_time}) के लिए सेट किया गया: '{parse_res.clean_message}'."

            self.memory.log_audit("create_reminder", f"{parse_res.clean_message} ({parse_res.local_display_time})", "executed")
            return AssistantResult(
                text=reply,
                response_language=language,
                detected_language=language,
                confidence=1.0,
                is_code_switched=False,
                action_executed=name,
            )

        if name == "list_reminders":
            reminders = self.memory.get_pending_reminders()
            if not reminders:
                reply = "You have no pending reminders, Sir."
                if language == "ta":
                    reply = "உங்களுக்கு நிலுவையில் உள்ள நினைவூட்டல்கள் எதுவும் இல்லை."
                elif language == "hi":
                    reply = "आपका कोई लंबित रिमाइंडर नहीं है।"
            else:
                items = []
                for r in reminders[:10]:
                    try:
                        rem_dt = datetime.fromisoformat(r["remind_at"].replace("Z", "+00:00"))
                        local_dt = rem_dt.astimezone()
                        due_str = local_dt.strftime("%b %d at %I:%M %p").lstrip("0")
                    except Exception:
                        due_str = r["remind_at"][:19]
                    items.append(f"• [#{r['id']}] {r['message']} (Due: {due_str})")
                reply = "Pending Reminders:\n" + "\n".join(items)
            return AssistantResult(
                text=reply,
                response_language=language,
                detected_language=language,
                confidence=1.0,
                is_code_switched=False,
                action_executed=name,
            )

        if name == "cancel_reminder":
            rid = intent.parameters.get("reminder_id")
            if rid is None:
                reply = "Please specify the ID of the reminder to cancel (e.g., 'cancel reminder 5')."
            else:
                success = self.memory.cancel_reminder(rid)
                if success:
                    reply = f"Reminder #{rid} has been cancelled."
                    if language == "ta":
                        reply = f"நினைவூட்டல் #{rid} ரத்து செய்யப்பட்டது."
                    elif language == "hi":
                        reply = f"रिमाइंडर #{rid} रद्द कर दिया गया है।"
                    self.memory.log_audit("cancel_reminder", f"reminder_id={rid}", "executed")
                else:
                    reply = f"Reminder #{rid} was not found or is already completed."
                    if language == "ta":
                        reply = f"நினைவூட்டல் #{rid} காணப்படவில்லை அல்லது ஏற்கனவே முடிந்துவிட்டது."
                    elif language == "hi":
                        reply = f"रिमाइंडर #{rid} नहीं मिला या पहले ही पूरा हो चुका है।"
            return AssistantResult(
                text=reply,
                response_language=language,
                detected_language=language,
                confidence=1.0,
                is_code_switched=False,
                action_executed=name,
            )

        if name == "start_developer_agent":
            task = intent.parameters.get("task", "").strip()
            if len(task) > 1000 or "\x00" in task:
                return AssistantResult(
                    text="Task parameter contains invalid characters or exceeds 1000 characters.",
                    response_language=language,
                    detected_language=language,
                    confidence=1.0,
                    is_code_switched=False,
                    action_executed=name,
                )

            raw_model = getattr(self.providers.get("ollama"), "active_model", "qwen2.5:0.5b")
            if not re.match(r"^[a-zA-Z0-9_\-\.:/]+$", raw_model):
                raw_model = "qwen2.5:0.5b"
            local_model = f"ollama/{raw_model}"

            aider_path = shutil.which("aider") or shutil.which("aider.exe")
            if not aider_path:
                cand = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages/PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0/LocalCache/local-packages/Python312/Scripts/aider.exe"
                if cand.is_file():
                    aider_path = str(cand)

            if aider_path and Path(aider_path).is_file():
                try:
                    args = [aider_path, "--model", local_model]
                    if task:
                        args.extend(["--message", task])
                    cflags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
                    subprocess.Popen(args, shell=False, creationflags=cflags)
                    msg = f"Developer assistant launched with model {local_model}."
                except Exception as exc:
                    msg = f"Failed to launch developer assistant: {exc}"
            else:
                msg = "Aider developer CLI was not found. Please install via 'pip install aider-chat'."

            return AssistantResult(
                text=msg,
                response_language=language,
                detected_language=language,
                confidence=1.0,
                is_code_switched=False,
                action_executed=name,
            )

        # Sensitive Actions Requiring Confirmation
        if name in ("system_shutdown", "system_restart", "clear_memory", "clean_system_cache"):
            desc_map = {
                "system_shutdown": "shut down your computer",
                "system_restart": "restart your computer",
                "clear_memory": f"clear session conversation memory for '{session_id}'",
                "clean_system_cache": "purge temporary system cache files",
            }
            desc = desc_map.get(name, name)

            def _executor() -> str:
                if name == "system_shutdown":
                    if os.name == "nt":
                        subprocess.run(["shutdown", "/s", "/t", "60"], check=False)
                        return "Shutdown scheduled in 60 seconds."
                    return "Simulated shutdown."
                elif name == "system_restart":
                    if os.name == "nt":
                        subprocess.run(["shutdown", "/r", "/t", "60"], check=False)
                        return "Reboot scheduled in 60 seconds."
                    return "Simulated reboot."
                elif name == "clear_memory":
                    cnt = self.conv_manager.clear_session()
                    return f"Cleared {cnt} conversation records."
                elif name == "clean_system_cache":
                    temp_dir = os.environ.get("TEMP", r"C:\Windows\Temp")
                    deleted = 0
                    for item in Path(temp_dir).glob("*"):
                        try:
                            if item.is_file():
                                item.unlink(missing_ok=True)
                                deleted += 1
                        except Exception:
                            pass
                    return f"System cache purged. Cleaned {deleted} temporary items. Systems operational, Sir."
                return "Completed."

            pending = self.security.register_pending_action(
                action_type=name,
                description=desc,
                command=f"intent:{name}",
                executor=_executor,
                language=language,
            )

            prompt_msg = (
                f"SECURITY CONFIRMATION REQUIRED: Are you sure you want to {desc}? "
                f"Please reply 'yes' / 'confirm' to execute, or 'no' / 'cancel' to abort."
            )
            if language == "ta":
                prompt_msg = (
                    f"பாதுகாப்பு உறுதிப்படுத்தல் தேவை: நீங்கள் நிச்சயமாக {desc} செய்ய விரும்புகிறீர்களா? "
                    f"தொடர 'ஆம்' அல்லது 'சரி' என்றும், ரத்து செய்ய 'வேண்டாம்' என்றும் பதிலளிக்கவும்."
                )
            elif language == "hi":
                prompt_msg = (
                    f"सुरक्षा पुष्टि आवश्यक: क्या आप वाकई {desc} करना चाहते हैं? "
                    f"जारी रखने के लिए 'हाँ' और रद्द करने के लिए 'नहीं' कहें।"
                )

            return AssistantResult(
                text=prompt_msg,
                response_language=language,
                detected_language=language,
                confidence=1.0,
                is_code_switched=False,
                requires_confirmation=True,
                pending_action=pending,
            )

        return None
