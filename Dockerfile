FROM python:3.11-slim

WORKDIR /app
COPY chaichai ./chaichai
COPY .env.example ./.env.example

RUN mkdir -p /app/data
ENV CHAICHAI_DATA_DIR=/app/data
ENV CHAICHAI_ADMIN_HOST=0.0.0.0
ENV CHAICHAI_ADMIN_PORT=8096

EXPOSE 8096
CMD ["python3", "-m", "chaichai"]
