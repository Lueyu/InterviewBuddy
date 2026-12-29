"""Constant generic Agent toolset (12 core tools + 4 code_* CodeSourceBridge primitives)."""
from app.ai.harness.tools.generic.code_tools import (
    CODE_LIST_TREE_SPEC,
    CODE_READ_SKELETONS_SPEC,
    CODE_READ_SLICES_SPEC,
    CODE_SEARCH_TEXT_SPEC,
    CodeListTreeArgs,
    CodeReadSkeletonsArgs,
    CodeReadSlicesArgs,
    CodeSearchTextArgs,
    CodeSliceSpec,
    code_list_tree_tool,
    code_read_skeletons_tool,
    code_read_slices_tool,
    code_search_text_tool,
)
from app.ai.harness.tools.generic.describe import (
    DESCRIBE_CAPABILITIES_SPEC,
    DescribeCapabilitiesArgs,
    describe_capabilities_tool,
)
from app.ai.harness.tools.generic.errors import teaching_error
from app.ai.harness.tools.generic.exec_tools import (
    RUN_READONLY_COMMAND_SPEC,
    SANDBOX_RUN_SPEC,
    RunReadonlyCommandArgs,
    SandboxRunArgs,
    run_readonly_command_tool,
    sandbox_run_tool,
)
from app.ai.harness.tools.generic.local_plugin_tool import (
    CALL_LOCAL_PLUGIN_SPEC,
    CallLocalPluginArgs,
    call_local_plugin_tool,
    describe_local_plugins,
    register_local_plugin_gateway,
)
from app.ai.harness.tools.generic.navigate_tool import (
    UI_NAVIGATE_SPEC,
    UiNavigateArgs,
    ui_navigate_tool,
)
from app.ai.harness.tools.generic.plan_tool import (
    UPDATE_PLAN_SPEC,
    PlanStepInput,
    UpdatePlanArgs,
    update_plan_tool,
)
from app.ai.harness.tools.generic.resource_tools import (
    GET_RESOURCE_SPEC,
    PROPOSE_RESOURCE_CHANGE_SPEC,
    QUERY_RESOURCES_SPEC,
    GetResourceArgs,
    ProposeResourceChangeArgs,
    QueryResourcesArgs,
    get_resource_tool,
    propose_resource_change_tool,
    query_resources_tool,
)
from app.ai.harness.tools.generic.route_manifest import (
    ALLOWED_ROUTE_PREFIXES,
    ALLOWED_SETTINGS_FOCUS,
    ALLOWED_SETTINGS_TABS,
    GUARDED_ROUTES,
    LEGACY_REDIRECTS,
)
from app.ai.harness.tools.generic.search_tool import (
    SEARCH_KNOWLEDGE_SPEC,
    WEB_SEARCH_SPEC,
    SearchKnowledgeArgs,
    WebSearchArgs,
    search_knowledge_tool,
    web_search_tool,
)
from app.ai.harness.tools.generic.settings_tools import (
    GET_SETTINGS_SPEC,
    PROPOSE_SETTINGS_PATCH_SPEC,
    GetSettingsArgs,
    ProposeSettingsPatchArgs,
    get_settings_tool,
    propose_settings_patch_tool,
)
from app.ai.harness.tools.generic.skill_tool import (
    LOAD_SKILL_SPEC,
    LoadSkillArgs,
    load_skill_tool,
)
from app.ai.harness.tools.generic.visual_tool import (
    RENDER_VISUAL_SPEC,
    RenderVisualArgs,
    render_visual_tool,
    validate_render_visual_call,
)
from app.ai.harness.tools.generic.web_search_guard import (
    reset_web_search_guard_state,
)
from app.ai.harness.tools.generic.workflow_tool import (
    RUN_WORKFLOW_SPEC,
    RunWorkflowArgs,
    run_workflow_tool,
)

CORE_WITHOUT_WEB_TOOL_SPECS = (
    DESCRIBE_CAPABILITIES_SPEC,
    GET_SETTINGS_SPEC,
    PROPOSE_SETTINGS_PATCH_SPEC,
    QUERY_RESOURCES_SPEC,
    GET_RESOURCE_SPEC,
    PROPOSE_RESOURCE_CHANGE_SPEC,
    RUN_WORKFLOW_SPEC,
    LOAD_SKILL_SPEC,
    RENDER_VISUAL_SPEC,
    UI_NAVIGATE_SPEC,
    SEARCH_KNOWLEDGE_SPEC,
    UPDATE_PLAN_SPEC,
)

CORE_WITH_WEB_TOOL_SPECS = (
    *CORE_WITHOUT_WEB_TOOL_SPECS,
    WEB_SEARCH_SPEC,
)

CODE_GENERIC_TOOL_SPECS = (
    CODE_LIST_TREE_SPEC,
    CODE_READ_SKELETONS_SPEC,
    CODE_READ_SLICES_SPEC,
    CODE_SEARCH_TEXT_SPEC,
)

EXEC_GENERIC_TOOL_SPECS = (
    RUN_READONLY_COMMAND_SPEC,
    SANDBOX_RUN_SPEC,
)

GENERIC_TOOL_SPECS = (
    *CORE_WITH_WEB_TOOL_SPECS,
    *CODE_GENERIC_TOOL_SPECS,
    *EXEC_GENERIC_TOOL_SPECS,
    CALL_LOCAL_PLUGIN_SPEC,
)

__all__ = [
    "ALLOWED_ROUTE_PREFIXES",
    "ALLOWED_SETTINGS_FOCUS",
    "ALLOWED_SETTINGS_TABS",
    "CALL_LOCAL_PLUGIN_SPEC",
    "CODE_GENERIC_TOOL_SPECS",
    "CODE_LIST_TREE_SPEC",
    "CODE_READ_SKELETONS_SPEC",
    "CODE_READ_SLICES_SPEC",
    "CODE_SEARCH_TEXT_SPEC",
    "CORE_WITHOUT_WEB_TOOL_SPECS",
    "CORE_WITH_WEB_TOOL_SPECS",
    "CallLocalPluginArgs",
    "CodeListTreeArgs",
    "CodeReadSkeletonsArgs",
    "CodeReadSlicesArgs",
    "CodeSearchTextArgs",
    "CodeSliceSpec",
    "DESCRIBE_CAPABILITIES_SPEC",
    "DescribeCapabilitiesArgs",
    "EXEC_GENERIC_TOOL_SPECS",
    "GENERIC_TOOL_SPECS",
    "GET_RESOURCE_SPEC",
    "GET_SETTINGS_SPEC",
    "GUARDED_ROUTES",
    "GetResourceArgs",
    "GetSettingsArgs",
    "LEGACY_REDIRECTS",
    "LOAD_SKILL_SPEC",
    "LoadSkillArgs",
    "PROPOSE_RESOURCE_CHANGE_SPEC",
    "PROPOSE_SETTINGS_PATCH_SPEC",
    "PlanStepInput",
    "ProposeResourceChangeArgs",
    "ProposeSettingsPatchArgs",
    "QUERY_RESOURCES_SPEC",
    "QueryResourcesArgs",
    "RENDER_VISUAL_SPEC",
    "RUN_READONLY_COMMAND_SPEC",
    "RUN_WORKFLOW_SPEC",
    "RenderVisualArgs",
    "RunReadonlyCommandArgs",
    "RunWorkflowArgs",
    "SANDBOX_RUN_SPEC",
    "SEARCH_KNOWLEDGE_SPEC",
    "SandboxRunArgs",
    "SearchKnowledgeArgs",
    "UI_NAVIGATE_SPEC",
    "UPDATE_PLAN_SPEC",
    "UiNavigateArgs",
    "UpdatePlanArgs",
    "WEB_SEARCH_SPEC",
    "WebSearchArgs",
    "call_local_plugin_tool",
    "code_list_tree_tool",
    "code_read_skeletons_tool",
    "code_read_slices_tool",
    "code_search_text_tool",
    "describe_capabilities_tool",
    "describe_local_plugins",
    "get_resource_tool",
    "get_settings_tool",
    "load_skill_tool",
    "propose_resource_change_tool",
    "propose_settings_patch_tool",
    "query_resources_tool",
    "register_local_plugin_gateway",
    "render_visual_tool",
    "reset_web_search_guard_state",
    "run_readonly_command_tool",
    "run_workflow_tool",
    "sandbox_run_tool",
    "search_knowledge_tool",
    "teaching_error",
    "ui_navigate_tool",
    "update_plan_tool",
    "validate_render_visual_call",
    "web_search_tool",
]
