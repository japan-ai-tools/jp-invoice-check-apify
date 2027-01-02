# pdfplumber is only for reading PDFs (pdfUrls). The checks themselves use the standard library only.
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir pdfplumber==0.11.11
COPY jpinvoice ./jpinvoice
COPY LICENSE ./
ENV PYTHONUNBUFFERED=1
RUN useradd --create-home app
USER app
# Apify sets ACTOR_WEB_SERVER_PORT; the server then listens on 0.0.0.0 and answers the readiness probe on GET /.
CMD ["python", "-m", "jpinvoice.http_server"]
