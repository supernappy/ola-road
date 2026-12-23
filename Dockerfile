FROM python:3.12-alpine
WORKDIR /app
COPY . .
ENV OLA_SERVE_DIR=/data PORT=8791
EXPOSE 8791
CMD ["python", "olaserve.py"]
