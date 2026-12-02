"""Unified Agent Orchestrator coordinating context, planning, permissions, and tool execution."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from jarvis.agent.context_builder import AssembledContext, ContextBuilder
from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.ai.base import BaseLLMProvider, LLMResponse
from jarvis.automation.permissions import PendingConfirmationAction, SecurityGate
from jarvis.core.command_registry import CommandRegistry
from jarvis.core.intent_router import IntentRouter, RoutedIntent
from jarvis.languages.policies import LanguagePolicyManager, LanguagePolicyResult
from jarvis.languages.registry import LanguageRegistry
from jarvis.core.conversation_manager import ConversationManager
from jarvis.memory.repository import MemoryRepository

logger = logging.getLogger("jarvis.agent.orchestrator")


@dataclass
class OrchestratorResult:
    """Master response package produced by the unified agent orchestrator."""

    text: str
    response_language: str
    detected_language: str
    confidence: float
    is_code_switched: bool
    requires_confirmation: bool = False
    pending_action: Optional[PendingConfirmationAction] = None
    action_executed: Optional[str] = None
    tool_result: Optional[ToolResult] = None
    provider_name: str = "orchestrator"
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def language(self) -> str:
        """Convenience alias for response_language."""
        return self.response_language


class AgentOrchestrator:
    """Central orchestration engine executing the 10-stage agent execution pipeline."""

    def __init__(
        self,
        tool_registry: ToolRegistry,
        context_builder: ContextBuilder,
        intent_router: IntentRouter,
        security_gate: SecurityGate,
        memory: MemoryRepository,
        conv_manager: ConversationManager,
        policy_manager: LanguagePolicyManager,
        providers: Dict[str, BaseLLMProvider],
        get_active_provider_name: Callable[[], str],
        max_input_length: int = 8000,
        authorization_service: Optional[Any] = None,
    ) -> None:
        self.tools = tool_registry
        self.context_builder = context_builder
        self.router = intent_router
        self.security = security_gate
        self.memory = memory
        self.conv_manager = conv_manager
        self.policy_manager = policy_manager
        self.providers = providers
        self.get_active_provider_name = get_active_provider_name
        self.max_input_length = max_input_length
        self.authorization_service = authorization_service

    def process(
        self,
        user_query: str,
        session_id: str = "default",
        force_language: Optional[str] = None,
        detected_language: str = "en",
        confidence: float = 1.0,
        is_code_switched: bool = False,
        secondary_language: Optional[str] = None,
    ) -> OrchestratorResult:
        """Execute the 10-stage processing pipeline for user input."""
        # STAGE 1: Ingestion & Bounding
        raw_text = (user_query or "").strip()
        if len(raw_text) > self.max_input_length:
            logger.warning(f"User query exceeded {self.max_input_length} characters; rejected.")
            return OrchestratorResult(
                text=f"Request exceeds maximum allowable length of {self.max_input_length} characters. Please shorten your request.",
                response_language="en",
                detected_language="en",
                confidence=1.0,
                is_code_switched=False,
            )

        # STAGE 2: Language Resolution
        policy: LanguagePolicyResult = self.policy_manager.determine_response_language(
            detected_language=force_language or detected_language,
            confidence=confidence,
            is_code_switched=is_code_switched,
            secondary_language=secondary_language,
        )
        resp_lang = policy.response_language

        if not raw_text:
            greet = "I am listening, Sir. How may I assist you?"
            if resp_lang == "ta":
                greet = "நான் கேட்கிறேன். நான் உங்களுக்கு எவ்வாறு உதவட்டும்?"
            elif resp_lang == "hi":
                greet = "मैं सुन रहा हूँ। मैं आपकी क्या सहायता कर सकता हूँ?"
            return OrchestratorResult(
                text=greet,
                response_language=resp_lang,
                detected_language=detected_language,
                confidence=confidence,
                is_code_switched=is_code_switched,
            )

        # Record incoming message in memory
        self.conv_manager.record_user_message(
            content=raw_text,
            language=detected_language,
            metadata={
                "code_switched": is_code_switched,
                "confidence": confidence,
            },
        )

        # STAGE 3: Security Gate Evaluation (Check pending confirmation)
        conf_eval = self.security.evaluate_confirmation(raw_text)
        if conf_eval is not None:
            confirmed, result_str = conf_eval
            if confirmed:
                reply = f"Confirmed and executed: {result_str}"
                status = "executed"
            else:
                reply = "Action canceled, Sir. No changes were made."
                if resp_lang == "ta":
                    reply = "நடவடிக்கை ரத்து செய்யப்பட்டது. எந்த மாற்றமும் செய்யப்படவில்லை."
                elif resp_lang == "hi":
                    reply = "कार्रवाई रद्द कर दी गई है। कोई बदलाव नहीं किया गया।"
                status = "rejected"

            self.memory.log_audit(
                action_type="confirmation_execution",
                command=raw_text,
                status=status,
                confirmed_by_user=confirmed,
                details=reply,
            )
            self.conv_manager.record_assistant_message(content=reply, language=resp_lang)
            return OrchestratorResult(
                text=reply,
                response_language=resp_lang,
                detected_language=detected_language,
                confidence=confidence,
                is_code_switched=is_code_switched,
            )

        # STAGE 4: Intent Classification & Routing
        routed_intent: Optional[RoutedIntent] = self.router.route(raw_text)

        # STAGE 5: Fast-Path Deterministic Tool Dispatch
        if routed_intent:
            tool_name = routed_intent.name
            tool_def = self.tools.get(tool_name)

            # Check if action requires confirmation
            if routed_intent.requires_confirmation or (tool_def and tool_def.permission_required):
                return self._handle_confirmation_required(
                    intent=routed_intent,
                    language=resp_lang,
                    session_id=session_id,
                )

            # Execute tool directly through registry if registered (subject to central authorization)
            if tool_def:
                params = dict(routed_intent.parameters)
                if "language" not in params:
                    params["language"] = resp_lang
                params["_session_id"] = session_id
                tool_res = self.tools.execute(tool_name, params)
                # If central authorization escalated tool to REQUIRE_APPROVAL, route to confirmation flow cleanly
                if (
                    not tool_res.success
                    and tool_res.metadata.get("decision") in ("REQUIRE_APPROVAL", "REQUIRE_REAUTHENTICATION")
                ):
                    return self._handle_confirmation_required(
                        intent=routed_intent,
                        language=resp_lang,
                        session_id=session_id,
                    )
                reply_text = str(tool_res.output if tool_res.output is not None else (tool_res.error or "Tool error"))
                self.memory.log_audit(
                    action_type=tool_name,
                    command=raw_text,
                    status="executed" if tool_res.success else "error",
                    details=reply_text,
                )
                self.conv_manager.record_assistant_message(content=reply_text, language=resp_lang)
                action_map = {
                    "save_note": "add_note",
                    "open_notepad": "open_notepad",
                    "open_calculator": "open_calculator",
                    "open_website": "open_website",
                    "create_reminder": "create_reminder",
                    "list_reminders": "list_reminders",
                    "cancel_reminder": "cancel_reminder",
                    "create_schedule": "create_schedule",
                    "list_schedules": "list_schedules",
                    "pause_schedule": "pause_schedule",
                    "resume_schedule": "resume_schedule",
                    "disable_schedule": "disable_schedule",
                    "cancel_schedule": "cancel_schedule",
                    "create_monitor": "create_monitor",
                    "list_alerts": "list_alerts",
                    "pause_monitor": "pause_monitor",
                    "resume_monitor": "resume_monitor",
                    "disable_monitor": "disable_monitor",
                    "explain_alert": "explain_alert",
                    "scheduler_health_summary": "scheduler_health_summary",
                    "remember_memory": "remember_memory",
                    "query_memory": "query_memory",
                    "update_memory_nl": "update_memory_nl",
                    "forget_memory": "forget_memory",
                    "explain_used_memories": "explain_used_memories",
                    "integrations_list": "integrations_list",
                    "integration_health_check": "integration_health_check",
                    "integration_disconnect": "integration_disconnect",
                    "integration_explain_failure": "integration_explain_failure",
                    "local_folder_find": "local_folder_find",
                    "start_developer_agent": "start_developer_agent",
                }
                action_name = action_map.get(tool_name)
                return OrchestratorResult(
                    text=reply_text,
                    response_language=resp_lang,
                    detected_language=detected_language,
                    confidence=1.0,
                    is_code_switched=False,
                    action_executed=action_name,
                    tool_result=tool_res,
                )

        # STAGE 6: Context Assembly & AI Reasoning
        tool_catalog = self.tools.get_tool_catalog_for_prompt()
        ctx: AssembledContext = self.context_builder.assemble_context(
            user_query=raw_text,
            target_language=resp_lang,
            tool_catalog_prompt=tool_catalog,
            session_id=session_id,
        )

        active_provider_key = self.get_active_provider_name()
        provider = self.providers.get(active_provider_key, self.providers.get("mock"))

        try:
            llm_resp: LLMResponse = provider.generate(
                prompt=raw_text,
                system_prompt=ctx.system_prompt,
                history=ctx.dialogue_history,
                target_language=resp_lang,
            )
            final_text = llm_resp.text if llm_resp.success else ""
        except Exception as exc:
            logger.warning(f"Provider '{active_provider_key}' raised error; falling back to local mock: {exc}")
            final_text = ""

        # Fallback to local rule-based if primary provider failed
        if not final_text:
            mock_provider = self.providers.get("mock")
            if mock_provider:
                rule_resp = mock_provider.generate(
                    prompt=raw_text,
                    system_prompt=ctx.system_prompt,
                    history=ctx.dialogue_history,
                    target_language=resp_lang,
                )
                final_text = rule_resp.text
                active_provider_key = "mock"

        # STAGE 7: Persistence & Reporting
        self.conv_manager.record_assistant_message(
            content=final_text,
            language=resp_lang,
            metadata={"provider": active_provider_key},
        )

        return OrchestratorResult(
            text=final_text,
            response_language=resp_lang,
            detected_language=detected_language,
            confidence=confidence,
            is_code_switched=is_code_switched,
            provider_name=active_provider_key,
        )

    def _handle_confirmation_required(
        self,
        intent: RoutedIntent,
        language: str,
        session_id: str,
    ) -> OrchestratorResult:
        """Register sensitive action into SecurityGate and generate confirmation prompt."""
        name = intent.name
        desc_map = {
            "system_shutdown": "shut down your computer",
            "system_restart": "restart your computer",
            "clear_memory": f"clear session conversation memory for '{session_id}'",
            "clean_system_cache": "purge temporary system cache files",
            "forget_memory": "permanently delete persistent memory matching your request",
            "integration_disconnect": "disconnect the integration and clear its stored credentials",
        }
        desc = desc_map.get(name, f"execute action '{name}'")

        # Issue a bound single-use approval token when CentralAuthorizationService is attached
        bound_token_id: Optional[str] = None
        if self.authorization_service is not None:
            from jarvis.security.authorization_service import map_tool_risk_to_unified

            tool_def = self.tools.get(name)
            risk_lvl = (
                map_tool_risk_to_unified(tool_def.risk_level)
                if tool_def is not None
                else None
            )
            res_hint = str(
                intent.parameters.get("path")
                or intent.parameters.get("target")
                or intent.parameters.get("memory_id")
                or ""
            )
            bound_tok = self.authorization_service.issue_approval(
                session_id=session_id,
                action=name,
                tool_id=name,
                resource=res_hint,
                arguments=dict(intent.parameters),
                risk_level=risk_lvl or map_tool_risk_to_unified("high"),
            )
            bound_token_id = bound_tok.token_id

        # Let the registered tool handler or fallback execute WITH bound authorization token
        def _executor() -> str:
            tool_def = self.tools.get(name)
            if tool_def and tool_def.handler:
                exec_params = dict(intent.parameters)
                exec_params["_session_id"] = session_id
                if bound_token_id:
                    exec_params["_approval_token"] = bound_token_id
                res = self.tools.execute(name, exec_params)
                return str(res.output if res.success else res.error)
            return "Executed."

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

        return OrchestratorResult(
            text=prompt_msg,
            response_language=language,
            detected_language=language,
            confidence=1.0,
            is_code_switched=False,
            requires_confirmation=True,
            pending_action=pending,
        )
