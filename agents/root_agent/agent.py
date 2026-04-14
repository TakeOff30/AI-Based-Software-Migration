from google.adk.agents import LoopAgent, SequentialAgent
from agents.code_retriever.agent import code_retriever_agent
from agents.code_migrator.agent import code_migrator_agent
from agents.migration_executor.agent import migration_executor_agent
from agents.migration_validator.agent import migration_validator_agent

root_agent = SequentialAgent(
    name='root_agent',
    description='Orchestrator agent for the software variant generation pipeline.',
    sub_agents=[
        code_retriever_agent,
        LoopAgent(
            name="migration_loop",
            max_iterations=5,
            sub_agents=[
                code_migrator_agent,
                migration_executor_agent,
                migration_validator_agent,
            ]
        )
    ]
)
