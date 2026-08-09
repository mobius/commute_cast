FROM ghcr.io/spark-arena/dgx-vllm-eugr-nightly-tf5:latest

ENV DEBIAN_FRONTEND=noninteractive \
    HF_HOME=/models/huggingface \
    PYTHONUNBUFFERED=1

RUN sed -i 's|http://ports.ubuntu.com/ubuntu-ports|https://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports|g' \
      /etc/apt/sources.list.d/ubuntu.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libsndfile1 sox \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN python3 -m pip install --no-cache-dir --timeout 120 \
      --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
      -r requirements.txt \
    && python3 -m pip install --no-cache-dir --timeout 120 --no-deps \
      --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
      qwen-tts==0.1.1
COPY server.py .

EXPOSE 8790
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8790"]
