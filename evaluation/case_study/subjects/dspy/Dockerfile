# syntax=docker/dockerfile:1
# Test image for the dspy subject. Dependencies come from the frozen PyPI proxy at the base-commit
# date (docker-compose service pypi-timemachine), so every build resolves what a developer got that day.
# The checkout is not baked in: the runner mounts the tree under test at /app, and the
# test script reinstalls it, so dependency changes made by the migration take effect.
FROM mirror.gcr.io/python:3.12.11

# soundfile, imported by dspy's audio tests, loads libsndfile.
RUN apt-get update && apt-get install -y --no-install-recommends libsndfile1 && rm -rf /var/lib/apt/lists/*

ENV PIP_INDEX_URL=http://localhost:5000/snapshot/2026-03-23 \
    PIP_TRUSTED_HOST=localhost \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/venv/bin:$PATH \
    HOME=/tmp

COPY stanfordnlp__dspy /tmp/base
RUN python -m venv /opt/venv \
 && pip install -q "/tmp/base[dev,test_extras]" setuptools wheel \
 && pip uninstall -q -y dspy \
 && rm -rf /tmp/base \
 && chmod -R a+rwX /opt/venv

# pytest's --deselect matches node-id prefixes (test_x also drops test_x_async); this plugin drops exact
# ids, and skips whole files listed without "::" (files that fail to import on the untouched tree).
COPY <<'PLUGIN' /opt/case_study/case_study_deselect.py
from pathlib import Path

LISTED = set(Path("/opt/case_study/deselect.txt").read_text().splitlines()) - {""}
FILES = {line for line in LISTED if "::" not in line}


def pytest_ignore_collect(collection_path, config):
    return str(collection_path.relative_to(config.rootpath)) in FILES or None


def pytest_collection_modifyitems(config, items):
    dropped = [item for item in items if item.nodeid in LISTED]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = [item for item in items if item.nodeid not in LISTED]
PLUGIN

# Tests that fail on the untouched tree in this image (see subjects/dspy/README.md for the reasons).
COPY <<'DESELECT' /opt/case_study/deselect.txt
tests/adapters/test_baml_adapter.py::test_baml_adapter_async_functionality
tests/adapters/test_baml_adapter.py::test_baml_adapter_with_code
tests/adapters/test_chat_adapter.py::test_chat_adapter_fallback_to_json_adapter_on_exception
tests/adapters/test_chat_adapter.py::test_chat_adapter_fallback_to_json_adapter_on_exception_async
tests/adapters/test_chat_adapter.py::test_chat_adapter_native_reasoning
tests/adapters/test_chat_adapter.py::test_chat_adapter_parses_float_with_underscores
tests/adapters/test_chat_adapter.py::test_chat_adapter_respects_use_json_adapter_fallback_flag
tests/adapters/test_chat_adapter.py::test_chat_adapter_toolcalls_native_function_calling
tests/adapters/test_chat_adapter.py::test_chat_adapter_toolcalls_vague_match
tests/adapters/test_chat_adapter.py::test_chat_adapter_with_code
tests/adapters/test_chat_adapter.py::test_empty_string_content_raises_adapter_parse_error
tests/adapters/test_chat_adapter.py::test_null_content_raises_adapter_parse_error
tests/adapters/test_json_adapter.py::test_json_adapter_fallback_to_json_mode_on_structured_output_failure
tests/adapters/test_json_adapter.py::test_json_adapter_fallback_to_json_mode_on_structured_output_failure_async
tests/adapters/test_json_adapter.py::test_json_adapter_json_mode_no_structured_outputs
tests/adapters/test_json_adapter.py::test_json_adapter_json_mode_no_structured_outputs_async
tests/adapters/test_json_adapter.py::test_json_adapter_native_reasoning
tests/adapters/test_json_adapter.py::test_json_adapter_not_using_structured_outputs_when_not_supported_by_model
tests/adapters/test_json_adapter.py::test_json_adapter_on_pydantic_model
tests/adapters/test_json_adapter.py::test_json_adapter_on_pydantic_model_async
tests/adapters/test_json_adapter.py::test_json_adapter_parse_raise_error_on_mismatch_fields
tests/adapters/test_json_adapter.py::test_json_adapter_toolcalls_native_function_calling
tests/adapters/test_json_adapter.py::test_json_adapter_toolcalls_no_native_function_calling
tests/adapters/test_json_adapter.py::test_json_adapter_with_code
tests/adapters/test_xml_adapter.py::test_xml_adapter_with_code
tests/clients/test_lm.py::test_async_lm_call
tests/clients/test_lm.py::test_async_lm_call_with_cache
tests/clients/test_lm.py::test_lm_history_size_limit
tests/clients/test_lm.py::test_logprobs_included_when_requested
tests/clients/test_lm.py::test_responses_api_tool_calls
tests/predict/test_chain_of_thought.py::test_chain_of_thought_with_manual_reasoning
tests/predict/test_chain_of_thought.py::test_chain_of_thought_with_native_reasoning
tests/primitives/test_base_module.py::test_module_history
tests/primitives/test_base_module.py::test_module_history_async
tests/primitives/test_base_module.py::test_module_history_with_concurrency
tests/signatures/test_adapter_image.py::test_different_mime_types
tests/signatures/test_adapter_image.py::test_image_input_formats[dspy_image_download-dspy.Image with download=True]
tests/signatures/test_adapter_image.py::test_image_input_formats[dspy_image_no_download-dspy.Image without download]
tests/signatures/test_adapter_image.py::test_image_input_formats[encoded_pil_image-encoded PIL image string]
tests/signatures/test_adapter_image.py::test_image_input_formats[pil_image-PIL Image]
tests/signatures/test_adapter_image.py::test_mime_type_from_response_headers
tests/signatures/test_adapter_image.py::test_pdf_from_file
tests/signatures/test_adapter_image.py::test_pdf_url_support
tests/signatures/test_adapter_image.py::test_predictor_save_load
tests/teleprompt/test_bootstrap_trace.py::test_bootstrap_trace_data
tests/utils/test_settings.py::test_dspy_context_with_async_task_group
tests/utils/test_settings.py::test_dspy_context_with_dspy_parallel
DESELECT

# Run scripts and the oracle, staged by the harness (oracle.stage_support): run_tests.sh, run_oracle.sh,
# offline_env.sh and oracle/ (README §4). Only the install and the suite command are this subject's.
COPY case_study_support/ /opt/case_study/

COPY <<'INSTALL' /opt/case_study/install.sh
cd /app && pip install -q --no-build-isolation -e ".[dev,test_extras]"
INSTALL

# Retry rounds set CASE_STUDY_MAXFAIL (runner.ROUND_MAXFAIL_ENV); the harness sets CASE_STUDY_JUNIT_DIR.
# --continue-on-collection-errors: a test file that still imports litellm must not stop every other test.
COPY <<'SUITE' /opt/case_study/run_suite.sh
cd /app || exit 3
exec python -m pytest -p no:cacheprovider -p no:warnings -rfE --tb=short -q --continue-on-collection-errors \
  ${CASE_STUDY_MAXFAIL:+--maxfail=$CASE_STUDY_MAXFAIL} ${CASE_STUDY_JUNIT_DIR:+--junitxml=$CASE_STUDY_JUNIT_DIR/suite.xml} \
  -p case_study_deselect tests
SUITE

WORKDIR /app
