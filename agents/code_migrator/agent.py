from google.adk.agents.llm_agent import Agent
from google.adk.models.lite_llm import LiteLlm
from google.genai import types as genai_types
from google.adk.tools.agent_tool import AgentTool
from system_prompts import code_migrator_system_prompt, migration_plan_formatter_system_prompt
from tools import filesystem, knowledge, diff_tools, reporting
from models import MigrationPlan
from utils.callbacks import repair_json_output
import os

migration_plan_formatter_agent = Agent(
    model=LiteLlm(model=os.getenv("MODEL")),
    name='migration_plan_formatter_agent',
    description='''
    Takes the result of the proposed patches to the target repository and saves it in the session state.
    ''',
    instruction=migration_plan_formatter_system_prompt,
    output_schema=MigrationPlan,
    output_key='migration_plan',
    after_model_callback=repair_json_output,
    generate_content_config=genai_types.GenerateContentConfig(temperature=0.1),
)

code_migrator_agent = Agent(
    model=LiteLlm(model=os.getenv("MODEL")),
    name='code_migrator_agent',
    description='''
    For each file containing a breaking API call site, looks up the correct replacement API
    via changelogs or web search, and produces a MigrationPlan with fully migrated file content
    and unified diffs ready for the executor to apply.
    ''',
    instruction=code_migrator_system_prompt,
    tools=[
        filesystem.read_file,
        knowledge.fetch_changelog,
        knowledge.web_search,
        diff_tools.compute_diff,
        reporting.append_report_section,
        AgentTool(agent=migration_plan_formatter_agent, skip_summarization=True)
    ],
    include_contents='none',
    generate_content_config=genai_types.GenerateContentConfig(temperature=0.1),
)