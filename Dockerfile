FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends git git-lfs openssh-client ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --uid 10001 --create-home review && mkdir /data && chown review:review /data
USER review
ENV REVIEW_DATA=/data PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["gunicorn","--bind","0.0.0.0:8000","--workers","2","--threads","4","--timeout","150","app:app"]
