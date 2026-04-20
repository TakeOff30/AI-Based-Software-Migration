import asyncio
import os

from dotenv import load_dotenv
load_dotenv()

import agentops
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from models import MigrationSpec, ValidationReport

from agents.root_agent.agent import root_agent
from utils import build_migration_spec, build_user_prompt, log_event, configure_log_file, close_log_file, log_write

APP_NAME = os.getenv("APP_NAME", "migration-pipeline")
USER_ID = os.getenv("USER_ID", "local-user")


async def run_pipeline(spec: MigrationSpec) -> ValidationReport | None:
    session_id = spec.target_repo_path.name
    log_path = configure_log_file()
    log_write(f"Log file: {log_path}")

    try:
        session_service = InMemorySessionService()
        await session_service.create_session(
            app_name=APP_NAME,
            user_id=USER_ID,
            session_id=session_id,
            state={
                "migration_spec": spec.model_dump_json(),
                "occurrence_manifest": "null",
                "migration_plan": "null",
                "execution_report": "null",
                "validation_report": "null",
            },
        )

        runner = Runner(agent=root_agent, app_name=APP_NAME, session_service=session_service)
        content = types.Content(role="user", parts=[types.Part(text=build_user_prompt(spec))])

        log_write("Starting migration pipeline...\n")
        current_author = None
        async for event in runner.run_async(user_id=USER_ID, session_id=session_id, new_message=content):
            if event.author and event.author != current_author:
                current_author = event.author
                log_write(f"\n{'=' * 60}\n  AGENT: {current_author}\n{'=' * 60}")

            log_event(event)

            if event.is_final_response() and event.author == root_agent.name and event.content:
                log_write("\n=== PIPELINE COMPLETE ===")
                log_write(event.content.parts[0].text.strip())

        session = await session_service.get_session(
            app_name=APP_NAME, user_id=USER_ID, session_id=session_id
        )
        raw = session.state.get("validation_report")
        if not raw or raw == "null":
            return None
        if isinstance(raw, dict):
            return ValidationReport.model_validate(raw)
        return ValidationReport.model_validate_json(raw)

    finally:
        close_log_file()


async def main() -> None:
    agentops.init(os.getenv("AGENTOPS_API_KEY"))
    spec = build_migration_spec()
    await run_pipeline(spec)


if __name__ == "__main__":
    asyncio.run(main())
