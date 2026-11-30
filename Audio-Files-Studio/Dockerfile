# =====================================================================
# Main Dockerfile (Consolidated Phase 1, 2 & 3)
# =====================================================================
FROM nvidia/cuda:12.4.1-cudnn-devel-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1
ENV VENV_PATH=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"
ENV PYTHONWARNINGS="ignore::FutureWarning:torch.jit._script"

WORKDIR /app

RUN mkdir -p /app/.nicegui && chmod 777 /app/.nicegui

RUN apt-get update && apt-get install -y \
    software-properties-common \
    curl \
    git \
    ffmpeg \
    rubberband-cli \
    librubberband2 \
    libsndfile1 \
    build-essential \
    cmake \
    espeak-ng \
    libespeak-ng1 \
    pkg-config \
    libavformat-dev \
    libavcodec-dev \
    libavdevice-dev \
    libavutil-dev \
    libavfilter-dev \
    libswscale-dev \
    libswresample-dev \
    && add-apt-repository ppa:deadsnakes/ppa -y \
    && apt-get update && apt-get install -y \
    python3.11 \
    python3.11-dev \
    python3.11-venv \
    && rm -rf /var/lib/apt/lists/*

RUN python3.11 -m venv $VENV_PATH

RUN pip install --upgrade pip setuptools wheel

# Pin NumPy to avoid ABI issues with torch 2.5
RUN pip install "numpy==1.26.4"

# Install PyTorch 2.5.1
RUN pip install \
    torch==2.5.1 torchaudio==2.5.1 --index-url https://download.pytorch.org/whl/cu121

# Pin transformers
RUN pip install "transformers==4.42.4"

# Install Coqui TTS (for XTTS)
RUN pip install "TTS"

# Build llama-cpp-python from source with AVX2 + CUDA flags (preserved from your previous Dockerfile)
RUN CMAKE_ARGS="-DGGML_NATIVE=off \
    -DGGML_AVX=on \
    -DGGML_AVX2=on \
    -DGGML_AVX512=off \
    -DGGML_F16C=on \
    -DGGML_FMA=on \
    -DGGML_CUDA=on" \
    pip install llama-cpp-python --no-binary llama-cpp-python --no-cache-dir

# Verify the stack before copying app code
RUN python -c "import torch; print(torch.__version__)" && \
    python -c "import transformers; print(transformers.__version__)" && \
    python -c "from TTS.api import TTS; print('Coqui import OK')"

# Install core app requirements
COPY requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt

# =====================================================================
# MERGED PHASE 3: Install remaining TTS engines and fix dependencies
# =====================================================================
RUN pip install --no-cache-dir styletts2 \
    && pip install --no-cache-dir "accelerate>=0.33.0" \
    && pip install --no-cache-dir "f5-tts>=0.1.0" \
    # Force older pyarrow, datasets, and numpy to maintain compatibility with torch/XTTS
    && pip install --no-cache-dir "pyarrow<16.0.0" "datasets<2.19.0" "numpy==1.26.4" \
    && pip install --no-cache-dir phonemizer \
    && pip install --no-cache-dir git+https://github.com/resemble-ai/Resemblyzer.git \
    && pip install --no-cache-dir git+https://github.com/myshell-ai/OpenVoice.git --no-deps

COPY . /app

RUN pip install -e .

# Accept Coqui license automatically
ENV COQUI_TOS_AGREED=1

# Persistent model cache
ENV TTS_HOME=/models
RUN mkdir -p /models

EXPOSE 8501

# Ensure CMD is the very last instruction
CMD ["python", "src/bookforge/ui/main.py"] 