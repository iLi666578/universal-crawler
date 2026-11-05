FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LANG=C.UTF-8

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY core/ ./core/
COPY adapters/ ./adapters/
COPY web/ ./web/
COPY api.py cli.py ./

EXPOSE 8000

# 默认起 Web；只想跑命令行就 `docker run ... python cli.py run adapters/xxx.yaml`
CMD ["python", "api.py"]
