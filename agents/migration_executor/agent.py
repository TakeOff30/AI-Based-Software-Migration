from google.adk.agents.llm_agent import Agent
from system_prompts import migration_executor_system_prompt
from models import ExecutionReport
from tools import write_tools, diff_tools
import os

migration_executor_agent = Agent(
    model=os.getenv("MODEL"),
    description='''
    Writes migrated file contents from a MigrationPlan to disk, enforcing source-repo and
    test-file guards, and produces an ExecutionReport with the status of each applied patch.
    ''',
    instruction=migration_executor_system_prompt,
    tools=[
        write_tools.copy_file,
        write_tools.write_file,
        write_tools.ensure_directory,
        diff_tools.apply_diff
    ],
    output_schema=ExecutionReport
)