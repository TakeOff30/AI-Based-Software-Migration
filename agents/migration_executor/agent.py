from google.adk.agents.llm_agent import Agent
from google.adk.models.lite_llm import LiteLlm
from google.genai import types as genai_types
from system_prompts import migration_executor_system_prompt, execution_report_formatter_system_prompt
from models import ExecutionReport
from tools import write_tools, diff_tools, reporting
from utils.callbacks import repair_json_output
from google.adk.tools.agent_tool import AgentTool
import os

execution_report_formatter_agent = Agent(
    model=LiteLlm(model=os.getenv("MODEL")),
    name='execution_report_formatter_agent',
    description='Converts MigrationExecutor write results into a structured ExecutionReport saved to session state.',
    instruction=execution_report_formatter_system_prompt,
    output_schema=ExecutionReport,
    output_key='execution_report',
    after_model_callback=repair_json_output,
    generate_content_config=genai_types.GenerateContentConfig(temperature=0.1),
)

migration_executor_agent = Agent(
    model=LiteLlm(model=os.getenv("MODEL")),
    name='migration_executor_agent',
    description='''
    Writes migrated file contents from a MigrationPlan to disk, enforcing source-repo and
    test-file guards, and produces an ExecutionReport with the status of each applied patch.
    ''',
    instruction=migration_executor_system_prompt,
    tools=[
        write_tools.ensure_directory,
        write_tools.write_file,
        write_tools.copy_file,
        diff_tools.apply_diff,
        reporting.append_report_section,
        AgentTool(agent=execution_report_formatter_agent, skip_summarization=True),
    ],
    include_contents='none',
    generate_content_config=genai_types.GenerateContentConfig(temperature=0.0),
)