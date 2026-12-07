FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir flask gunicorn
COPY prompt_manager/__init__.py prompt_manager/mcp_core.py prompt_manager/orrery_app.py prompt_manager/prompts.py prompt_manager/storage.py prompt_manager/
ENV PROMPT_MANAGER_FILE=/data/prompts.json
EXPOSE 8080
CMD ["gunicorn", "-b", "0.0.0.0:8080", "-w", "2", "prompt_manager.orrery_app:app"]
