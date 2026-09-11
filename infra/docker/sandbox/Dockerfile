# Throwaway execution image for model-written pandas code (ADR-003).
# One container per execution; the adapter runs it with --network none, --read-only,
# memory/CPU limits and a tmpfs on /workspace, then removes it.
#
# No network, no root: the code inside is untrusted model output derived from user
# input. It gets data.json in, writes a table/PNG/text to /workspace/out,
# and nothing else. Anything it needs is baked in here.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # Headless plotting; no display, no GUI toolkit in the image.
    MPLBACKEND=Agg \
    # Root fs is read-only at runtime; matplotlib needs a writable cache dir.
    MPLCONFIGDIR=/tmp/mpl

RUN pip install --no-cache-dir \
      numpy==2.1.3 \
      pandas==2.2.3 \
      matplotlib==3.9.2 \
    && mkdir -p /workspace/out \
    && chown -R 65534:65534 /workspace

WORKDIR /workspace
# nobody/nogroup: cannot install packages or own files outside /workspace.
USER 65534:65534

# The adapter streams main.py (+ data.json) into the /workspace tmpfs after start and
# recreates out/ there, because the tmpfs hides this directory at runtime.
CMD ["python", "/workspace/main.py"]
