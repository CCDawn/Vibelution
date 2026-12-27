# `core/web/services` — Agent 全量索引

> **读者：coding Agent。** 写入前用本表定位 facade / pack。
> 规则：`docs/standards/development-standard.md` §8.3 / §24；总图：`docs/guides/ownership.md`。
> 数据：模块 docstring + routes 引用扫描 + tests 引用（启发式，非穷尽）。
> 验证以代码 import 与 `tests/select_tests.py` 为准。

## 用法

```text
1. 关键词 / facade 名 → 下方 Domain 表
2. Pack 非空 → 先读 Pack/README.md；改 pack 不堆 facade
3. Pack 空 → 改该 *_service.py；复杂逻辑再拆 pack
4. Routes → core/web/routes/<path>
5. Tests → tests/<file>；空则 select_tests.py
```

## Pack 域（有独立 README）

| Pack | Facade | README |
| --- | --- | --- |
| `session/` | `session_service.py` | [session/README.md](session/README.md) |
| `financial_report/` | `financial_report_service.py` | [financial_report/README.md](financial_report/README.md) |
| `financial_backtest/` | `financial_backtest_service.py` | [financial_backtest/README.md](financial_backtest/README.md) |
| `financial_rebalance/` | `financial_rebalance_service.py` | [financial_rebalance/README.md](financial_rebalance/README.md) |
| `team_workflow/` | `team_workflow_orchestration_service.py` | [team_workflow/README.md](team_workflow/README.md) |
| `team/` | `team_service.py` | [team/README.md](team/README.md) |
| `team_knowledge/` | `team_knowledge_service.py` | [team_knowledge/README.md](team_knowledge/README.md) |
| `agent_directory/` | `agent_directory_service.py` | [agent_directory/README.md](agent_directory/README.md) |
| `personal_assistant_project/` | Canonical personal-assistant query tool | [personal_assistant_project/README.md](personal_assistant_project/README.md) |
| `agent_perception/` | `agent_perception_service.py` | [agent_perception/README.md](agent_perception/README.md) |
| `runtime_scene/` | `runtime_scene_service.py` | [runtime_scene/README.md](runtime_scene/README.md) |

## 统计

- Facade `*_service.py`：**91**
- 有 pack README：**8**
- 仅单文件 facade：**83**

## Domain 速查

| Domain | Facades |
| --- | ---: |
| Session / Chat hot path (`session`) | 2 |
| Team workflow / SC / experiment (`team_workflow`) | 2 |
| Team registry / canvas (`team`) | 3 |
| Agent directory / config (`agent`) | 24 |
| Chat room / conversation index (`chat`) | 3 |
| Knowledge / RAG (`knowledge`) | 5 |
| Memory (`memory`) | 4 |
| Research / Challenge Cup (`research`) | 5 |
| Self / Supervised evolution (`evolution`) | 13 |
| Runtime / runtime scene (`runtime`) | 4 |
| Launcher / Reset (`launcher`) | 3 |
| Config / Provider / Model / Theme (`config`) | 7 |
| Workbench contract / preferences (`workbench`) | 2 |
| Git (`git`) | 1 |
| Logs / Diagnostics (`ops`) | 2 |
| Workspace files (`workspace`) | 1 |
| Tools registry (`tools`) | 1 |
| Skills (`skills`) | 2 |
| Pet (`pet`) | 2 |
| Computer Use (`computer_use`) | 1 |
| Data processing (`data`) | 1 |
| User content markdown (`content`) | 1 |
| Other (`other`) | 2 |

## 代码新鲜度分层（code_freshness.py）

`code_freshness.py` 是「运行代码是否落后」的唯一权威，对外经 `GET /api/runtime/code-freshness`（离线对照：`scripts/code_freshness_report.py`）。分层清单（`layers`，各层 `{current, action}`）：

| 层 | 判定对象 | 生效动作 |
| --- | --- | --- |
| `frontend` | 运行中的界面 release vs active release | `reload_page` / `restart_backend` |
| `backend` | 工作台后端运行指纹 vs 磁盘 HEAD | `restart_backend` |
| `desktopShell` | 桌面壳（Electron bundle/asar） | `replace_shell` |
| `assistantHost` | 个人助理宿主进程指纹（`assistant-host-fingerprint.json`），仅仓库直跑形态判定；打包版随桌面壳更新，报 `covered_by_desktop_shell` 不单独判定 | `reload_assistant_host`（由 Electron 主进程 stop+start 完成） |

`requiredAction` 优先级：`replace_shell` > `restart_backend` > `reload_assistant_host` > `reload_page` > `none`。变更路径分桶见 `classify_changed_paths`（`assistant_host` 桶只收仅影响个人助理宿主的路径）。

## Session / Chat hot path

重启时，`session/restart_resume_pending.py` 在进程间文件锁内合并待恢复轮次。`session/startup_recovery.py` 根据会话日志、停止记录和恢复子轮决定是否接续。恢复开关关闭、临时读取失败时保留待处理记录。验收覆盖 `test_restart_resume_marker_unified.py` 和 `test_session_startup_recovery.py`。

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `session_service.py` | Real chat session payloads for the web workbench. | `session/` | `agents.py`, `cli_agents.py`, `sessions.py` | `test_session_fork.py`, `test_agent_reset_direct_session_safety.py` |
| `session_archive_service.py` | Session-level archive/unarchive (ZCode-style lightweight archive). | — | `session_archive.py` | `test_session_archive_service.py` |

## Team workflow / SC / experiment

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `generic_team_workflow_service.py` | User-defined sequential workflows with native Session execution. | `team_workflow/generic/` | `generic_team_workflows.py` | `test_generic_team_workflows.py` |
| `team_workflow_orchestration_service.py` | Team workflow orchestration and candidate-store service. | `team_workflow/` | `team_workflows/_models.py`, `team_workflows/challenge_cup_dev_controls.py`, `team_workflows/experiment.py`, `team_workflows/knowledge.py`, `team_workflows/orchestration.py` | `test_candidate_session_read_gate.py`, `test_source_collection_writeback_recovery.py`, `test_evidence_relation_feedback.py` |

## Team registry / canvas

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `team_bundle_service.py` | Team bundle export / import. | — | `team_bundles.py` | `test_team_bundle_routes.py`, `test_team_bundle_service.py` |
| `team_service.py` | Team registry and organization canvas service. | `team/` | `agents.py`, `research_evidence.py`, `research_loop.py`, `team_workflows/challenge_cup_dev_controls.py`, `team_workflows/challenge_cup_real_batch.py` | `test_agent_reset_direct_session_safety.py`, `test_question_experiment_retire.py` |
| `team_template_service.py` | Reusable Team templates for demo and onboarding flows. | — | `team_templates.py` | `test_team_template_routes.py` |

## Agent directory / config

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `agent_bulk_delete_service.py` | Bulk Agent delete/archive orchestration helpers. | — | `agents.py` | `test_agent_reset_direct_session_safety.py`, `test_agent_bulk_route_contract.py`, `test_team_service.py` |
| `agent_bulk_edit_service.py` | Bulk Agent edit orchestration helpers. | — | `agents.py` | `test_agent_bulk_edit_service.py` |
| `agent_capabilities_service.py` | Read-only Agent capability templates, diagnostics, and bounded local probes. | — | `agents.py` | `test_agent_capabilities_service.py` |
| `agent_config_change_service.py` | Append-only private drafts and revision evidence for Agent configuration. | — | `agents.py` | `test_agent_config_ssot_contract.py`, `test_agent_config_change_service.py`, `test_agent_config_change_route_contract.py` |
| `agent_config_workspace_service.py` | Read-only Agent configuration workspace aggregation. | — | `agents.py` | `test_agent_config_ssot_contract.py`, `test_team_service.py`, `test_tool_approval_flow.py` |
| `agent_directory_service.py` | Persistent AgentInstance registry for chat-facing agents. | `agent_directory/` | `agents.py` | `test_agent_config_ssot_contract.py`, `test_agent_reset_direct_session_safety.py` |
| `agent_mode_binding_service.py` | Mode-to-Agent binding store for configurable Agent runtimes. | — | `agents.py` | `test_agent_reset_direct_session_safety.py`, `test_team_service.py`, `test_self_evolution_control_service.py` |
| `agent_model_binding_repair_service.py` | Repair unhealthy Agent LLM bindings against verified healthy candidates. | — | — | `test_agent_model_binding_repair_service.py` |
| `agent_model_candidate_service.py` | Read-only projection of configured and observed Provider models for Agents. | — | — | `test_session_llm_selection.py`, `test_agent_model_candidate_service.py` |
| `agent_model_promotion_service.py` | Atomic promotion of one observed Provider model into one Agent binding. | — | `agents.py` | `test_agent_config_workspace_routes.py`, `test_agent_model_promotion_service.py` |
| `agent_operation_service.py` | Shared Agent catalog operations for HTTP routes and governed tools. | — | `agents.py` | `test_project_operation_tools.py` |
| `agent_perception_service.py` | Operator-scoped perception configuration, bounded source reads and native background runs. | `agent_perception/` | `agents.py` | `test_agent_perception_policy.py`, `test_agent_perception_service.py`, `test_agent_perception_routes.py`, `test_agent_perception_runtime.py` |
| `financial_assistant_service.py` | Financial specialist entry and explicit setup over native Agent/Session/knowledge lifecycle. | — | `financial_assistant.py` | `test_financial_assistant_service.py` |
| `personal_assistant_service.py` | Personal assistant singleton, public overview and indexed project reads over native authorities. | [`personal_assistant_project/`](personal_assistant_project/README.md) | `personal_assistant.py` and canonical assistant tools | `test_personal_assistant_service.py`, `test_personal_assistant_api.py`, `test_personal_assistant_tools.py`, `test_personal_assistant_project_query.py`, `test_personal_assistant_windows_read.py` |
| `personal_assistant_session_rotation.py` | Personal-assistant-only bootstrap direct-session rotation, bounded <=2KB handoff archive, read-only archival of superseded sessions, and rollback. | — | `core/assistant_runtime/native.py`, `core/agent_plugins/personal_assistant_dialogue.py` | `test_assistant_session_rotation.py` |
| `personal_assistant_dispatches_service.py` | Read-only dispatch and receipt tracking over native Agent inbox records. | — | `personal_assistant.py` | `test_personal_assistant_dispatches_api.py` |
| `personal_assistant_patrol_service.py` | Throttled dispatch follow-ups, receipt digestion wakeups and attention digests over native inbox records. | — | Web lifecycle and `personal_attention_service.py` | `test_personal_assistant_patrol_service.py` |
| `personal_affairs_service.py` | Agent-scoped todos, schedules and goals over the personal-affairs domain store; exports the due-affair attention collector for the dual-channel notifier. | `core/agent_plugins/personal_affairs/` | `personal_assistant_affairs.py` | `test_personal_affairs.py` |
| `personal_assistant_computer_service.py` | Operator-selected single-window consent, one-shot action confirmation, pause/takeover and cancellation; driver and vision helpers retain their own boundaries. | — | `personal_assistant_computer.py` and canonical assistant tools | `test_personal_assistant_computer*.py` |
| `personal_attention_service.py` | Read-only projection of knowledge-review, anomaly and affair-reminder attention from native task authorities. | — | `personal_assistant.py` | `test_personal_attention_service.py` |
| `personal_attention_completion_service.py` | Read-only dispatch receipt, successful run and Session completion attention with freshness and deduplication bounds. | — | `personal_attention_service.py` | `test_personal_attention_completion_service.py` |
| `financial_backtest_service.py` | Durable historical AI decisions, simulation, recovery and export. | `financial_backtest/` | `financial_backtests.py` | `test_financial_backtest_execution.py`, `test_financial_backtest_runtime.py`, `test_financial_backtest_integration.py`, `test_financial_backtest_model.py`, `test_financial_ai_backtest_routes.py` |
| `financial_market_service.py` | Read-only public A-share quotes, OHLC and search with source/time/unit validation. | — | `financial_assistant.py` | `test_financial_market_service.py` |
| `financial_paper_service.py` | Simulation-only ledger for the financial Agent. | `financial_paper/` | `financial_paper.py` | `test_financial_paper_service.py` |
| `financial_portfolio_service.py` | Read-only portfolio research derived from an Agent's paper ledger. | — | `financial_portfolio.py` | `test_financial_portfolio_service.py` |
| `financial_rebalance_service.py` | Research-linked target allocations, deterministic risk and approved atomic paper execution. | `financial_rebalance/` | `financial_portfolio.py` | `test_financial_rebalance.py`, `test_financial_rebalance_routes.py`, `test_financial_rebalance_ledger.py` |
| `financial_preferences_service.py` | Explicit user preferences over canonical Agent personal memory. | — | `financial_preferences.py` | `test_financial_preferences_service.py` |
| `financial_report_service.py` | Bounded exports from an owned financial Agent's canonical completed research Turn. | `financial_report/` | `financial_reports.py` | `test_financial_report_service.py` |
| `financial_research_service.py` | Read-only market screening and cited stock research projections. | — | `financial_research.py` | `test_financial_research_service.py` |
| `financial_team_service.py` | Native financial multi-analyst collaboration. | `financial_team/` | `financial_team.py` | `test_financial_team_service.py`, `test_financial_team_coordinator.py` |
| `financial_job_service.py` | Owned batch occurrences and Beijing-time research schedules over native financial runs. | `financial_jobs/` | `financial_jobs.py` | `test_financial_job_service.py`, `test_financial_job_routes.py` |
| `financial_report_service.py` | Owner-checked exact completed Turn export without a second report store. | `financial_report/` | `financial_reports.py` | `test_financial_report_service.py`, `test_financial_report_routes.py` |
| `agent_plugin_service.py` | Trusted first-party Agent plugin catalog and binding facade. | — | `agent_plugins.py` | `test_virtual_human_life_api.py` |
| `agent_role_tool_profile_service.py` | Single source of truth for fixed-role Agent tool profiles. | — | — | `test_tool_policy_evaluator.py`, `test_tool_authorization_contract.py`, `test_agent_role_tool_profile_service.py` |
| `agent_tool_governance_service.py` | Controlled Agent tool-permission governance. | — | `agents.py` | `test_agent_support_route_contract.py`, `test_agent_config_workspace_service.py`, `test_agent_lifecycle_create_delete.py` |
| `cli_agent_service.py` | Controlled non-interactive adapters for external CLI coding agents. | — | — | `test_cli_agent_service.py` |
| `cli_agent_terminal_service.py` | Persistent terminal sessions for configured CLI Agent adapters. | — | `cli_agents.py` | `test_cli_agent_task_kernel.py`, `test_web_lifecycle.py`, `test_cli_agent_service.py` |
| `project_agent_bus_service.py` | Project-level Agent communication bus. | — | `project_agent_bus.py` | `test_candidate_session_read_gate.py`, `test_team_service.py`, `test_team_member_direct_session.py` |
| `prompt_template_service.py` | Prompt template index service for AgentInstance configuration. | — | `agents.py` | `test_context_prefix_freeze.py`, `test_self_evolution_control_service.py`, `test_agent_role_tool_profile_service.py` |
| `supervised_agent_service.py` | Persistent AgentInstance alignment for supervised evolution roles. | — | `agents.py`, `evolution.py` | `test_team_structure_packs.py`, `test_session_service.py`, `test_agent_config_workspace_service.py` |

## Chat room / conversation index

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `chat_room_service.py` | Chat room orchestration for multi-session agent discussion. | — | `agents.py`, `chat_rooms.py`, `team_workflows/hypothesis_first.py` | `test_agent_reset_direct_session_safety.py`, `test_research_workflow_snapshot_projection.py` |
| `conversation_service.py` | Unified conversation index for direct agents and group rooms. | — | `conversations.py`, `sessions.py` | `test_session_workspace_isolation.py`, `test_web_session_routes.py`, `test_multi_agent_conversations.py` |
| `conversation_timeline_service.py` | Conversation timeline projection for chat session messages. | — | — | `test_conversation_timeline_service.py` |

## Knowledge / RAG

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `source_trust.py` | Bounded source metadata shared by RAG retrieval and unified search. | — | — | `test_source_trust.py` |
| `rag_retrieval_service.py` | Governed RAG retrieval helpers for Team Knowledge. | — | `knowledge.py` | `test_rag_retrieval_service.py`, `test_session_document_attachments.py` |
| `knowledge_read_service.py` | Bounded Agent-facing pages and linked source citations; ACL and eligibility remain on Team Knowledge. | — | Agent tool only | `test_knowledge_read_service.py`, `test_team_knowledge_tools.py` |
| `rag_vector_index_service.py` | File-backed metadata for optional RAG vector indexing. | — | — | `test_challenge_cup_knowledge_migration.py`, `test_developer_sandbox_path_routing.py`, `test_memory_cleanup_service.py` |
| `team_knowledge_service.py` | Team-scoped knowledge base storage and governance service. | `team_knowledge/` | `knowledge.py` | `test_context_prefix_freeze.py`, `test_candidate_session_read_gate.py`, `test_workflow_binding_evidence_ssot.py` |
| `unified_knowledge_search_service.py` | Unified read-only search boundary for governed memory and formal knowledge. | — | — | `test_unified_knowledge_search_github_projects.py`, `test_unified_knowledge_search_user_content.py` |

## Memory

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `github_project_library_service.py` | Persistent public GitHub clones with a generated index; `github_project_governance_catalog.py` owns pinned governance assessments, not clone identity or runtime acceptance. | — | `memory.py` | `test_unified_knowledge_search_github_projects.py`, `test_github_project_library_service.py`, `test_github_project_governance_catalog.py`, `test_reuse_research_contract.py` |
| `memory_cleanup_service.py` | Hard-delete cleanup helpers for Memory Library targets. | — | `memory.py` | `test_web_memory_routes.py`, `test_memory_cleanup_service.py`, `test_select_tests.py` |
| `memory_graph_service.py` | Read-only project memory knowledge graph service. | — | `memory.py` | `test_team_knowledge_service.py`, `test_web_memory_routes.py` |
| `memory_service.py` | Agent memory overview and user management service. | — | `memory.py` | `test_self_evolution_autonomous_loop_runtime.py`, `test_supervised_conversation_harness_adapter.py`, `test_codebase_map_builder.py` |

## Research / Challenge Cup

R3 分段执行由 `research_r3_runtime.py` 领取任务，`research_r3_coordinator.py` 在独占工作目录后校验已提交的进度，`research_dawn_worker.py` 的子进程在写入期间持有独立的锁。接管遇到旧写入时归还本次租约，等后续轮询。首次升级前须确认旧版计算进程已退出。独立运行的 R4 作业沿用自己的调度和恢复流程。`research_task_recovery.py` 仅在确认业务记录缺失且超过宽限期时将登记项标为过期。

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `challenge_cup_versioning_service.py` | Lightweight Challenge Cup candidate versioning ledger. | — | — | `test_challenge_cup_versioning_service.py`, `test_challenge_cup_operations_tools.py` |
| `research_batch_service.py` | R3 批处理作业、Worker 租约 fencing 与内容寻址产物服务。 | — | `research_autodl.py`, `research_r3.py` | `test_research_dawn_cycle.py`, `test_research_r3_coordinator_core.py`, `test_research_batch_service_r3.py` |
| `research_dawn_runtime_service.py` | R4 长期常驻 Dawn 运行时的持久化控制面服务。 | — | `research_r4.py` | `test_research_dawn_runtime_service_r4.py` |
| `research_evidence_service.py` | Web-facing ClaimEvidence service with no formal knowledge side effects. | — | `research_evidence.py` | `test_workflow_binding_evidence_ssot.py`, `test_research_evidence_routes.py` |
| `research_knowledge_service.py` | Dawn 科研平台 R2：科研知识流、团队角色、ACL 与 MemoryPolicy。 | — | — | `test_research_knowledge_service.py` |
| `research_ledger_service.py` | Dawn 科研平台 R1：可靠科研账本最小内核。 | — | `research_autodl.py`, `research_r3.py` | `test_research_ledger_projection.py`, `test_research_round_package.py`, `test_research_dawn_cycle.py` |
| `research_loop_service.py` | Template-driven research loop orchestration service. | — | `research_loop.py` | `test_research_loop_service.py`, `test_memory_storage_finalization.py`, `test_challenge_cup_operations_tools.py` |
| `research_organization_service.py` | Research organization graph and communication bus. | — | `research.py` | `test_context_prefix_freeze.py`, `test_research_organization_tools.py`, `test_research_organization_service.py` |
| `research_registry_service.py` | R3 模型注册表、独立评测与候选晋级服务。 | — | `research_r3.py` | `test_research_registry_service_r3.py`, `test_research_dawn_runtime_service_r4.py`, `test_research_r3_coordinator_core.py` |
| `research_service.py` | Web service facade for Research theme discovery. | — | `research.py` | `test_research_agent_config_ssot.py`, `test_research_theme_discovery.py` |

## Self / Supervised evolution

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `chat_review_service.py` | Web payloads for reviewed chat-dataset candidates. | — | `evolution.py` | `test_web_app.py`, `test_web_session_message_curation.py`, `test_web_evolution_routes.py` |
| `evolution_runtime_projection_service.py` | Unified runtime projections for evolution workspace surfaces. | — | `evolution.py` | `test_evolution_promotion_lane.py`, `test_evolution_runtime_projection_service.py` |
| `evolution_service.py` | Real supervised evolution payloads for the web workbench. | — | `evolution.py` | `test_web_app.py`, `test_self_evolution_service.py`, `test_runtime_scene_package_diagnosis.py` |
| `self_evolution_autonomous_loop_service.py` | Persistent no-score orchestration for user-approved self-evolution loops. | — | `evolution.py` | `test_self_evolution_autonomous_loop_service.py` |
| `self_evolution_campaign_service.py` | Bounded campaigns delegating every candidate to the single-loop owner. | — | `evolution.py` | `test_self_evolution_campaign_service.py`, `test_self_evolution_campaign_integration.py`, `test_self_evolution_campaign_routes.py` |
| `self_evolution_control_service.py` | Bounded self-evolution run control for the web workbench. | — | `agents.py`, `evolution.py` | `test_web_app.py`, `test_self_evolution_autonomous_loop_runtime.py`, `test_team_structure_packs.py` |
| `self_evolution_service.py` | Real self-evolution payloads for the web workbench. | — | `evolution.py` | `test_web_app.py`, `test_self_evolution_service.py`, `test_web_config_routes.py` |
| `supervised_candidate_integration_service.py` | Transactional Git integration for supervised evolution candidates. | — | — | `test_supervised_worktree_evolution_service.py`, `test_supervised_candidate_integration_service.py` |
| `supervised_candidate_runtime_service.py` | Isolated execution contract for a supervised candidate harness. | — | — | `test_supervised_candidate_runtime_service.py`, `test_supervised_candidate_evidence_subprocess.py` |
| `supervised_control_service.py` | Live supervised run control for the web workbench. | — | `evolution.py` | `test_web_app.py`, `test_web_config_routes.py`, `test_session_chat_stream_e2e.py` |
| `supervised_judge_quality_service.py` | Supervised judge-quality panel service (read-only accumulation surface). | — | `evolution.py` | `test_evaluator_quality_pipelines.py`, `test_judge_agreement_stats.py` |
| `supervised_rubric_promotion_service.py` | Rubric promotion gate service (evaluate + gated promote). | — | `evolution.py` | `test_rubric_promotion_gate.py` |
| `supervised_worktree_evolution_service.py` | Supervised worktree self-evolution loop for the web workbench. | — | `evolution.py` | `test_web_app.py`, `test_supervised_runtime_activation_intent.py`, `test_evaluator_loop_wiring.py` |

## Runtime / runtime scene

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `runtime_manager_control_service.py` | Lightweight runtime-manager control checks for web services. | — | — | `test_runtime_manager_control_service.py`, `test_select_tests.py` |
| `runtime_scene_service.py` | Structured runtime scene bundles for frontend inspection and agent diagnosis. | `runtime_scene/` | `agents.py`, `knowledge.py`, `launcher.py`, `logs.py`, `runtime.py` | `test_storage_migration.py`, `test_web_app.py`, `test_chat_next_state_signals.py` |
| `runtime_service.py` | Runtime summary helpers for the web shell. | — | `runtime.py` | `test_web_app.py`, `test_supervised_candidate_runtime_service.py`, `test_research_workflow_meeting_driver_recovery.py` |
| `runtime_task_query_service.py` | Read-only query projection over the unified runtime task registry. | — | `runtime_tasks.py` | `test_runtime_tasks_routes.py` |

## Launcher / Reset

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `launcher_service.py` | Compatibility facade for the standalone Launcher service. | — | `launcher.py` | `test_launcher_status_live_observe.py`, `test_launcher_scene_control_log.py`, `test_vibelution_desktop_entry.py` |
| `mobile_pairing_service.py` | Short-lived, single-use pairing codes for connecting a phone to a workbench instance. | — | `mobile_pairing.py` | — |
| `reset_service.py` | Compatibility alias for Launcher-owned reset maintenance. | — | — | `test_reset_service.py`, `test_challenge_cup_reset_service.py` |

## Config / Provider / Model / Theme

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `avatar_image_service.py` | User avatar image storage helpers for the web workbench. | — | `config.py` | `test_web_config_routes.py` |
| `config_service.py` | Config workspace helpers for the web workbench. | — | `config.py` | `test_config_editor_ssot.py`, `test_web_config_routes.py`, `test_provider_config_service.py` |
| `model_capability_probe_service.py` | Bounded runtime capability probes for configured LLM models. | — | — | `test_model_capability_probe_service.py` |
| `model_capability_service.py` | Shared model capability inference for web services. | — | — | — |
| `model_config_steward_service.py` | Autonomous configuration steward for configured LLM providers and models. | — | — | `test_assistant_model_steward_loop.py`, `test_model_config_steward_service.py` |
| `model_reference_service.py` | LLM model reference lifecycle helpers. | — | `config.py` | `test_web_config_routes.py`, `test_provider_config_service.py`, `test_model_reference_service.py` |
| `provider_config_service.py` | Draft-only Provider registry orchestration for the config workbench. | — | `config.py` | `test_web_config_routes.py`, `test_provider_config_service.py`, `test_config_redaction.py` |
| `chatgpt_subscription_service.py` | Safe ChatGPT plan account commands over the shared encrypted LLM credential owner. | `core/llm/chatgpt_subscription/README.md` | `chatgpt_subscription.py` | `test_web_chatgpt_subscription_routes.py`, `test_chatgpt_subscription_auth.py` |
| `theme_background_service.py` | Workbench theme background image storage helpers. | — | `config.py` | `test_web_config_routes.py`, `test_theme_background_service.py` |
| `tool_policy_configuration_service.py` | Versioned Agent ToolPolicy configuration, validation, and explain projections. | — | `agents.py` | `test_agent_support_route_contract.py`, `test_agent_tool_policy_configuration.py` |

## Workbench contract / preferences

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `workbench_contract_service.py` | Shared workbench contract helpers for frontend-facing defaults and availability. | — | — | `test_web_config_routes.py` |
| `workbench_ui_preferences_service.py` | Instance-local durable Workbench UI preferences (layout, shell chrome). | — | `workbench_ui.py` | `test_workbench_ui_preferences_service.py`, `test_workbench_ui_route_contract.py` |

## Git

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `git_status_service.py` | Git status and local commit helpers for the web workbench. | — | `git.py` | `test_git_status_service.py`, `test_web_git_routes.py`, `test_coordination_scene.py` |

## Logs / Diagnostics

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `diagnostics_service.py` | Health diagnostics helpers for the web workbench. | — | `diagnostics.py` | `test_log_diagnostics.py` |
| `log_service.py` | Log tree, preview, and guarded cleanup helpers. | — | `logs.py` | `test_web_config_routes.py`, `test_agent_log_context.py`, `test_web_runtime_routes.py` |

## Workspace files

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `file_service.py` | Workspace file tree and preview helpers. | — | `files.py` | `test_web_file_routes.py`, `test_tool_policy_evaluator.py`, `test_tool_authorization_contract.py` |

## Tools registry

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `tool_registry_service.py` | Tool registry service for the local web workbench. | — | `tools.py` | `test_tool_registry_service.py`, `test_computer_use_tool.py`, `test_agent_episodic_memory_tool.py` |

## Skills

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `skill_library_service.py` | External memory-backed skill library indexing and search. | — | — | `test_skill_library_service.py` |
| `skill_service.py` | Read-only skill library service for the web workbench. | — | `skills.py` | `test_web_app.py`, `test_skill_service.py` |

## Pet

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `activity_snapshot.py` | Shared session, work run and approval projection. Overview skips completion reads. Notifications reuse the session cache or read the latest 100 indexed rows on cold start. | — | Personal assistant, completion feed and desktop pet | `test_pet_activity_service.py`, `test_personal_assistant_service.py` |
| `pet_activity_service.py` | Read-only desktop-pet projection over native Session authorities. | — | `pet.py` | `test_pet_web_actions.py`, `test_pet_activity_service.py` |
| `pet_service.py` | Pet space summary helpers. | — | `pet.py` | `test_pet_web_actions.py` |

## Computer Use

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `computer_use_service.py` | Controlled Computer Use service for sandbox browser automation. | — | `computer_use.py` | `test_computer_use_tool.py`, `test_developer_sandbox_path_routing.py` |
| `personal_assistant_desktop_service.py` | Opt-in Notepad window scope, single-use observations, bounded Cua actions and disk verification; [operator setup](../../../docs/ops/config/desktop-cua.md). | — | Canonical personal-assistant tools only | `test_personal_assistant_desktop.py`, `test_cua_driver_client.py` |

## Data processing

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `data_processing_service.py` | Generic data processing substrate for agent-driven intake pipelines. | — | `data_processing.py` | `test_question_experiment_retire.py`, `test_candidate_session_read_gate.py`, `test_data_processing_service.py` |

## User content markdown

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `user_content_markdown_service.py` | User markdown content space (read/index/delete semantics for workbench). | — | `user_content.py` | `test_web_user_content_routes.py`, `test_team_knowledge_tools.py`, `test_user_content_markdown_service.py` |

## Other

| Facade | 职责（docstring） | Pack | Routes（主） | Tests（启发式） |
| --- | --- | --- | --- | --- |
| `prompt_reflection_service.py` | GEPA-style prompt reflection orchestration for supervised evolution. | — | `evolution.py` | `test_prompt_reflection.py` |
| `virtual_human_life_service.py` | Web/runtime facade for the trusted virtual-human-life plugin. | — | `virtual_human_life.py` | `test_virtual_human_life_api.py`, `test_virtual_human_life_tools.py`, `test_virtual_human_life_delivery_v2.py` |

## 硬边界（所有 facade）

| MUST | MUST NOT |
| --- | --- |
| Route 薄；业务在 service/pack | Route 直写 store / 无界业务 |
| 有 pack 时新逻辑进 pack + re-export | 只在 facade 无限堆实现 |
| 公共 JSON 有 `response_model` | 无故升高 untyped endpoint 预算 |
| Projection 只读派生 | Projection 第二写入 |
| 改后聚焦测试 | 无验证声称完成 |

## 维护

- 新增 `*_service.py`：同一 PR 更新本表一行（或重跑生成脚本）。
- 拆 pack：填 Pack 列并添加 `README.md`（30 秒 routing 表）。
- Docstring 第一句 = 一句话职责（本索引依赖）。
- 重生成：`python scripts/_gen_services_readme.py`
