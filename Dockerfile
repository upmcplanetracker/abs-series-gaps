FROM docker.io/library/python:3.15-slim
WORKDIR /app
COPY abs_series_gaps/ abs_series_gaps/
RUN useradd --uid 10001 --no-create-home app && install -d -o app /config
USER app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python", "-m", "abs_series_gaps"]
