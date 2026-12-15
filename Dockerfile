FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY sdfs ./sdfs
RUN pip install --no-cache-dir .
ENV PYTHONUNBUFFERED=1
EXPOSE 9000
ENTRYPOINT ["sdfs"]
CMD ["server", "--root", "/data", "--port", "9000"]
