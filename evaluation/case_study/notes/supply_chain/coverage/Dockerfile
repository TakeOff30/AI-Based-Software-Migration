# Coverage runs only: the case-study image plus the system libraries some subjects' tests load
# (Tk for neural-amp-modeler's GUI module, libsndfile for soundfile in dspy's tests, a C toolchain for sdists such as evdev).
FROM ai-based-software-migration-case-study
RUN apt-get update && apt-get install -y --no-install-recommends tk8.6 libtk8.6 libsndfile1 build-essential \
 && rm -rf /var/lib/apt/lists/*
