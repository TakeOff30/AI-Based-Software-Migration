from google.adk.agents.llm_agent import Agent
from google.genai import types as genai_types
from system_prompts import migration_validator_system_prompt
from models import ValidationReport
from tools import execution, reporting
from utils.callbacks import escalate_on_terminal_validation, repair_json_output
from utils.llm_factory import make_llm

migration_validator_agent = Agent(
    model=make_llm(),
    name='migration_validator_agent',
    description='''
    Runs the target repository's test suite, parses failures into structured TestFailure items
    with source locations, and decides whether the pipeline should succeed, retry, or abort.
    ''',
    instruction=migration_validator_system_prompt,
    tools=[
        execution.run_tests,
        execution.run_command,
        reporting.append_report_section,
        reporting.save_report,
    ],
    output_schema=ValidationReport,
    output_key='validation_report',
    after_model_callback=repair_json_output,
    after_agent_callback=escalate_on_terminal_validation,
    include_contents='none',
    generate_content_config=genai_types.GenerateContentConfig(temperature=0.0),
)
