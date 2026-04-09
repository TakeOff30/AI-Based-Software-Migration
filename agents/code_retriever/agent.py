from google.adk.agents.llm_agent import Agent
from system_prompts import code_retriever_system_prompt
from dotenv import load_dotenv
from tools import filesystem
from models import OccurrenceManifest
import os


load_dotenv()

code_retriever_agent = Agent(
    model=os.getenv("MODEL"),
    name='code_retriever_agent',
    description='''
    Scans the target repository for all call sites that use APIs from packages changed between 
    the source and target SBOM, producing an OccurrenceManifest for the migration pipeline.
    ''',
    instruction=code_retriever_system_prompt,
    tools=[
        filesystem.get_imports, 
        filesystem.grep_pattern, 
        filesystem.list_files, 
        filesystem.read_file,
    ],
    output_schema=OccurrenceManifest
)
