# Minimal Ubuntu task image for the terminal-first OSWorld adapter.
# The suite drives the container through its shell (DockerBridge) and judges
# vm_file_* / vm_command_line* state via docker exec; GUI/VNC is the opt-in
# degraded branch and is not required for the native evaluators.
ARG BASE_IMAGE=ubuntu:24.04
FROM ${BASE_IMAGE}

RUN mkdir -p /app /home/user && chmod 0777 /app /home/user
WORKDIR /app
