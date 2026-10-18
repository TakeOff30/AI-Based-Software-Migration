# Gemini CLI on top of a subject's test image (case_study_<id>, built by the runner), so the CLI
# runs the same tests in the same environment as the pipeline. Built by evaluation/case_study/gemini_cli.py.
ARG BASE
FROM node:22-slim@sha256:c3de60bf2f9dd0ac6370e6117950ff62d6e339527e7472301c9c78a017978392 AS cli
# Must match GEMINI_CLI_VERSION in gemini_cli.py.
ARG GEMINI_CLI_VERSION=0.63.0
RUN npm install -g --no-fund --no-audit @google/gemini-cli@${GEMINI_CLI_VERSION}

FROM ${BASE}
COPY --from=cli /usr/local/bin/node /usr/local/bin/node
COPY --from=cli /usr/local/lib/node_modules/@google/gemini-cli /opt/gemini-cli
RUN ln -s /opt/gemini-cli/bundle/gemini.js /usr/local/bin/gemini && chmod -R a+rX /opt/gemini-cli
# The CLI's tests run on the host in the subject image (gemini_cli.TestRequestService); here the oracle
# source would only let the agent read the tests that decide success, which the pipeline cannot.
RUN rm -rf /opt/case_study/oracle
