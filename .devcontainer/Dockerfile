# Home Assistant Custom Integration Development Container
# Reference: https://developers.home-assistant.io/docs/development_environment/

FROM mcr.microsoft.com/devcontainers/python:3.14

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    SHELL=/usr/bin/zsh

# Install system dependencies required by Home Assistant and media processing
RUN apt-get update && apt-get install -y --no-install-recommends \
    # Build essentials
    build-essential \
    cmake \
    autoconf \
    pkg-config \
    # Media processing (required for media_player components)
    ffmpeg \
    libturbojpeg0 \
    libturbojpeg0-dev \
    # FFmpeg development libraries (required for av/PyAV package - stream component)
    libavformat-dev \
    libavcodec-dev \
    libavdevice-dev \
    libavutil-dev \
    libavfilter-dev \
    libswscale-dev \
    libswresample-dev \
    # Network capture (useful for debugging)
    libpcap-dev \
    # Bluetooth support
    libbluetooth-dev \
    # Additional tools
    curl \
    wget \
    jq \
    iproute2 \
    util-linux \
    # Shell enhancements
    zsh \
    fzf \
    # Clean up
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Switch to vscode user for remaining setup
USER vscode

# Set up Oh My Zsh for better terminal experience
RUN sh -c "$(curl -fsSL https://raw.githubusercontent.com/ohmyzsh/ohmyzsh/master/tools/install.sh)" "" --unattended || true

# Set working directory
WORKDIR /workspaces

# Default command
CMD ["sleep", "infinity"]
