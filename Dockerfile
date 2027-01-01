FROM python:3.12-alpine
WORKDIR /app
COPY review_window.py example.json ./
USER 65534:65534
ENTRYPOINT ["python", "-I", "-B", "review_window.py"]
CMD ["--replay", "example.json"]
