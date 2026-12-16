FROM python:3.12-slim

# Pango/GObject: WeasyPrint, which Marker uses to render DOCX/PPTX/XLSX/HTML before conversion
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# CPU-only torch wheel: the server has no GPU, and the CUDA build is several GB larger
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt

ENV XDG_CACHE_HOME=/models HF_HOME=/models/huggingface
COPY doclite doclite
COPY scripts scripts
COPY tests tests

CMD ["python", "scripts/benchmark.py", "/testset"]
