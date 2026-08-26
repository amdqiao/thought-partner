FROM python:3.12-slim

# Dependencies first, so editing source does not invalidate the pip layer.
COPY agent-service/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

WORKDIR /app
COPY agent-service/ /app/
COPY prompts/ /app/prompts/

# Unbuffered so `docker compose logs -f` shows output as it happens rather than in
# blocks whenever the pipe buffer fills.
ENV PYTHONUNBUFFERED=1

EXPOSE 8080
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080", "--log-level", "warning"]
