# syntax=docker/dockerfile:1
# Pinned to a digest, so a build only uses a base image that was in a pull request. Dependabot keeps it current.
FROM docker.io/library/python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
WORKDIR /app
# User first: this layer never changes, so code edits rebuild only the layers below.
RUN useradd --uid 1000 --user-group --no-create-home app && install -d -o 1000 -g 1000 /config
COPY abs_series_gaps/ abs_series_gaps/
# The root filesystem is read-only at run time, so compile now instead of on every start.
RUN python -m compileall -q --invalidation-mode unchecked-hash abs_series_gaps
USER 1000:1000
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
# Unhealthy when the loop has shown no sign of life for 2 hours (see docs/CONFIGURATION.md).
HEALTHCHECK --interval=5m --timeout=30s --start-period=2m --retries=2 \
    CMD ["python", "-m", "abs_series_gaps", "--health"]
ENTRYPOINT ["python", "-m", "abs_series_gaps"]
