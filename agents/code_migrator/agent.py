from google.adk.agents.llm_agent import Agent
from system_prompts import code_migrator_system_prompt
from tools import knowledge
from models import MigrationPlan
import os

code_migrator_agent = Agent(
    model=os.getenv("MODEL"),
    description='''
    For each file containing a breaking API call site, looks up the correct replacement API
    via changelogs or web search, and produces a MigrationPlan with fully migrated file content
    and unified diffs ready for the executor to apply.
    ''',
    instruction=code_migrator_system_prompt,
    tools=[
        knowledge.web_search,
        knowledge.fetch_changelog
    ],
    output_schema=MigrationPlan
)