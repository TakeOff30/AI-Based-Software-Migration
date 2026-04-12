from google.adk.agents.llm_agent import Agent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools.agent_tool import AgentTool
from system_prompts import code_retriever_system_prompt, manifest_formatter_system_prompt
from tools import filesystem, reporting
from models import OccurrenceManifest
from utils.callbacks import repair_json_output
import os

manifest_formatter_agent = Agent(
    model=LiteLlm(model=os.getenv("MODEL")),
    name='manifest_formatter_agent',
    description='''
    Takes the result of a repository listing and analysis and saves it in the session state.
    ''',
    instruction=manifest_formatter_system_prompt,
    output_schema=OccurrenceManifest,
    output_key='occurrence_manifest',
    after_model_callback=repair_json_output,
)

code_retriever_agent = Agent(
    model=LiteLlm(model=os.getenv("MODEL")),
    name='code_retriever_agent',
    description='''
    Scans the target repository for all call sites that use APIs from packages changed between
    the source and target SBOM, producing an OccurrenceManifest for the migration pipeline.
    ''',
    instruction=code_retriever_system_prompt,
    tools=[
        filesystem.list_files,
        filesystem.read_file,
        filesystem.get_imports,
        filesystem.grep_pattern,
        filesystem.parse_ast_calls,
        reporting.append_report_section,
        AgentTool(agent=manifest_formatter_agent, skip_summarization=True)
    ],
    include_contents='none',
)

