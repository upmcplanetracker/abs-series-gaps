FROM docker.io/library/python:3.15-slim
WORKDIR /app
COPY abs_series_gaps/ abs_series_gaps/
RUN useradd --uid 1000 --user-group --no-create-home app && install -d -o 1000 -g 1000 /config
USER 1000:1000
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python", "-m", "abs_series_gaps"]
