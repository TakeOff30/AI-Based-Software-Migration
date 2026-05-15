from google.adk.agents.llm_agent import Agent
from google.genai import types as genai_types
from google.adk.tools.agent_tool import AgentTool
from system_prompts import migration_executor_system_prompt, execution_report_formatter_system_prompt
from models import ExecutionReport
from tools import write_tools, diff_tools, reporting
from utils.callbacks import repair_json_output
from utils.llm_factory import make_llm

execution_report_formatter_agent = Agent(
    model=make_llm(),
    name='execution_report_formatter_agent',
    description='Converts MigrationExecutor write results into a structured ExecutionReport saved to session state.',
    instruction=execution_report_formatter_system_prompt,
    output_schema=ExecutionReport,
    output_key='execution_report',
    after_model_callback=repair_json_output,
    generate_content_config=genai_types.GenerateContentConfig(temperature=0.1),
)

migration_executor_agent = Agent(
    model=make_llm(),
    name='migration_executor_agent',
    description='''
    Applies unified diffs from a MigrationPlan to the target repository on disk, enforcing
    source-repo and test-file guards, and produces an ExecutionReport with the status of each patch.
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
